"""Weekly Waste Watch: compare two scans and send the digest to Slack or email.

Everything here works on saved ScanResult JSON, so the scan and the digest can run in
different places (a laptop, a GitHub Action, or the hosted Weekly Waste Watch service).
"""
from __future__ import annotations

import html
import json
import os
import smtplib
import urllib.request
from dataclasses import dataclass, field
from email.message import EmailMessage

from .report import AUDIT_URL, SITE, _link, _money
from .scanner import CHECKS, Finding, ScanResult

TOP_N = 5


def _key(f: Finding) -> tuple[str, str, str]:
    return (f.check, f.region, f.resource_id)


@dataclass
class Change:
    current_total: float
    previous_total: float | None
    new: list[Finding] = field(default_factory=list)
    resolved: list[Finding] = field(default_factory=list)

    @property
    def has_previous(self) -> bool:
        return self.previous_total is not None

    @property
    def delta(self) -> float:
        return round(self.current_total - (self.previous_total or 0), 2)

    @property
    def new_total(self) -> float:
        return round(sum(f.monthly_cost_usd or 0 for f in self.new), 2)

    @property
    def resolved_total(self) -> float:
        return round(sum(f.monthly_cost_usd or 0 for f in self.resolved), 2)

    def summary_line(self) -> str:
        if not self.has_previous:
            return "First scan: this is your baseline."
        parts = []
        if self.new:
            parts.append(f"{len(self.new)} new ({_money(self.new_total)}/month)")
        if self.resolved:
            parts.append(f"{len(self.resolved)} cleaned up ({_money(self.resolved_total)}/month saved)")
        if not parts:
            parts.append("no change in resources")
        arrow = "up" if self.delta > 0 else "down" if self.delta < 0 else "flat"
        return (f"Since last scan: {', '.join(parts)}. Total is {arrow} "
                f"{_money(abs(self.delta))}/month.")


def compare(current: ScanResult, previous: ScanResult | None) -> Change:
    if previous is None:
        return Change(current.total_monthly_usd, None)
    prev = {_key(f): f for f in previous.findings}
    cur = {_key(f): f for f in current.findings}
    return Change(
        current_total=current.total_monthly_usd,
        previous_total=previous.total_monthly_usd,
        new=sorted((f for k, f in cur.items() if k not in prev),
                   key=lambda f: -(f.monthly_cost_usd or 0)),
        resolved=sorted((f for k, f in prev.items() if k not in cur),
                        key=lambda f: -(f.monthly_cost_usd or 0)),
    )


def _by_check(r: ScanResult) -> list[tuple[str, int, float]]:
    agg: dict[str, list[float]] = {}
    for f in r.findings:
        a = agg.setdefault(f.check, [0, 0.0])
        a[0] += 1
        a[1] += f.monthly_cost_usd or 0
    return sorted(((c, int(n), round(v, 2)) for c, (n, v) in agg.items()), key=lambda t: -t[2])


def _title(r: ScanResult) -> str:
    return f"Weekly Waste Watch: {_money(r.total_monthly_usd)}/month of AWS waste"


def _scope(r: ScanResult) -> str:
    return f"Account {r.account_id or 'unknown'} · {len(r.regions)} region(s) · {r.scanned_at}"


def _line(f: Finding) -> str:
    name = f" ({f.name})" if f.name and f.name != f.resource_id else ""
    return f"{_money(f.monthly_cost_usd)}/mo · {f.check} · {f.region} · {f.resource_id}{name}: {f.reason}"


# --- Slack --------------------------------------------------------------------

def _mrkdwn_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_payload(current: ScanResult, previous: ScanResult | None = None,
                  source: str = "digest") -> dict:
    ch = compare(current, previous)
    blocks: list[dict] = [
        {"type": "header", "text": {"type": "plain_text", "text": _title(current)[:150]}},
        {"type": "context", "elements": [{"type": "mrkdwn",
                                          "text": _mrkdwn_escape(_scope(current))}]},
        {"type": "section", "text": {"type": "mrkdwn", "text": _mrkdwn_escape(
            f"*{_money(current.total_monthly_usd * 12)}/year* across "
            f"{len(current.findings)} resources. {ch.summary_line()}")}},
    ]
    if ch.new:
        lines = "\n".join("• " + _mrkdwn_escape(_line(f)) for f in ch.new[:TOP_N])
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn", "text": f"*New this week*\n{lines}"[:2900]}})
    if current.findings:
        lines = "\n".join("• " + _mrkdwn_escape(_line(f)) for f in current.findings[:TOP_N])
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn", "text": f"*Biggest items*\n{lines}"[:2900]}})
        by = "\n".join(f"• {_mrkdwn_escape(CHECKS.get(c, c))}: {n} · {_money(v)}/mo"
                       for c, n, v in _by_check(current))
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn", "text": f"*By check*\n{by}"[:2900]}})
    else:
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn", "text": "No waste found. Nice and tidy."}})
    if current.errors:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": _mrkdwn_escape(
            f"{len(current.errors)} check(s) could not run (missing permission?).")}]})
    blocks.append({"type": "actions", "elements": [
        {"type": "button", "text": {"type": "plain_text", "text": "Get a reviewed cleanup plan"},
         "url": _link(AUDIT_URL, source)},
    ]})
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text":
        "Read-only scan by Cloud Waste Detector. Prices are us-east-1 list estimates."}]})
    return {"text": f"{_title(current)}. {ch.summary_line()}", "blocks": blocks}


def send_slack(webhook_url: str, payload: dict, timeout: int = 15) -> None:
    if not webhook_url.startswith("https://"):
        raise ValueError("Slack webhook URL must start with https://")
    req = urllib.request.Request(webhook_url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (https only)
        if resp.status >= 300:
            raise RuntimeError(f"Slack answered HTTP {resp.status}")


# --- Email ----------------------------------------------------------------------

def email_content(current: ScanResult, previous: ScanResult | None = None,
                  source: str = "digest") -> tuple[str, str, str]:
    """Return (subject, plain text, HTML)."""
    ch = compare(current, previous)
    subject = _title(current)
    if ch.has_previous and ch.new:
        subject += f" ({len(ch.new)} new)"
    audit = _link(AUDIT_URL, source)

    text = [subject, _scope(current), "",
            f"{_money(current.total_monthly_usd * 12)}/year across {len(current.findings)} resources.",
            ch.summary_line(), ""]
    if ch.new:
        text += ["New this week:"] + [f"  - {_line(f)}" for f in ch.new[:TOP_N]] + [""]
    if current.findings:
        text += ["Biggest items:"] + [f"  - {_line(f)}" for f in current.findings[:TOP_N]] + [""]
        text += ["By check:"] + [f"  - {CHECKS.get(c, c)}: {n}, {_money(v)}/month"
                                 for c, n, v in _by_check(current)] + [""]
    text += ["Want a human-reviewed cleanup plan? " + audit, "",
             "Read-only scan. Nothing was changed in your account."]

    e = html.escape

    def rows(fs: list[Finding]) -> str:
        return "".join(
            f"<tr><td style='padding:6px 10px;text-align:right;white-space:nowrap'>"
            f"<b>{e(_money(f.monthly_cost_usd))}</b></td>"
            f"<td style='padding:6px 10px'>{e(f.check)}</td>"
            f"<td style='padding:6px 10px'>{e(f.region)}</td>"
            f"<td style='padding:6px 10px;font-family:monospace'>{e(f.resource_id)}</td>"
            f"<td style='padding:6px 10px;color:#475569'>{e(f.reason)}</td></tr>" for f in fs)

    def table(title: str, fs: list[Finding]) -> str:
        if not fs:
            return ""
        return (f"<h3 style='margin:24px 0 8px;font-size:15px'>{e(title)}</h3>"
                "<table style='border-collapse:collapse;width:100%;font-size:13px;"
                f"border:1px solid #e2e8f0'>{rows(fs[:TOP_N])}</table>")

    body = (
        "<div style='font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:680px;"
        "margin:auto;color:#0f172a'>"
        "<div style='background:#1e1b4b;color:#fff;padding:20px 24px;border-radius:10px 10px 0 0'>"
        "<div style='font-size:13px;opacity:.8'>Cloud Waste Detector · Weekly Waste Watch</div>"
        f"<div style='font-size:28px;font-weight:700;margin-top:6px'>"
        f"{e(_money(current.total_monthly_usd))}<span style='font-size:15px;font-weight:400'>"
        f"/month</span></div>"
        f"<div style='font-size:13px;opacity:.8'>{e(_scope(current))}</div></div>"
        "<div style='padding:16px 24px;border:1px solid #e2e8f0;border-top:0;"
        "border-radius:0 0 10px 10px'>"
        f"<p style='margin:0 0 4px'>{e(ch.summary_line())}</p>"
        + table("New this week", ch.new) + table("Biggest items", current.findings)
        + (f"<p style='margin-top:16px'>No waste found. Nice and tidy.</p>"
           if not current.findings else "")
        + f"<p style='margin-top:24px'><a href='{e(audit)}' style='background:#4f46e5;color:#fff;"
          "padding:10px 16px;border-radius:6px;text-decoration:none'>Get a reviewed cleanup "
          "plan</a></p><p style='font-size:12px;color:#64748b;margin-top:20px'>Read-only scan. "
          "Prices are us-east-1 on-demand estimates.</p></div></div>")
    return subject, "\n".join(text), body


@dataclass
class SmtpConfig:
    host: str
    port: int = 587
    user: str | None = None
    password: str | None = None
    sender: str | None = None
    starttls: bool = True

    @classmethod
    def from_env(cls) -> "SmtpConfig | None":
        host = os.environ.get("CLOUDWASTE_SMTP_HOST")
        if not host:
            return None
        return cls(host=host, port=int(os.environ.get("CLOUDWASTE_SMTP_PORT", "587")),
                   user=os.environ.get("CLOUDWASTE_SMTP_USER"),
                   password=os.environ.get("CLOUDWASTE_SMTP_PASSWORD"),
                   sender=os.environ.get("CLOUDWASTE_SMTP_FROM"),
                   starttls=os.environ.get("CLOUDWASTE_SMTP_STARTTLS", "true") != "false")


def send_email(cfg: SmtpConfig, to: list[str], subject: str, text: str, html_body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.sender or cfg.user or "cloudwaste@localhost"
    msg["To"] = ", ".join(to)
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
    with smtplib.SMTP(cfg.host, cfg.port, timeout=30) as s:
        if cfg.starttls:
            s.starttls()
        if cfg.user and cfg.password:
            s.login(cfg.user, cfg.password)
        s.send_message(msg)
