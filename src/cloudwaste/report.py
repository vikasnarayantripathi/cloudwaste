"""Turn a ScanResult into text, Markdown or JSON."""
from __future__ import annotations

import json

from .scanner import CHECKS, ScanResult

SITE = "https://cloudwastedetector.pages.dev"
AUDIT_URL = SITE + "/audit"
API_URL = ("https://rapidapi.com/quimztech-solutions-baselayer-quimztech-solutions-"
           "baselayer-default/api/cloud-waste-detector1")


def _link(url: str, source: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}utm_source={source}&utm_medium=oss&utm_campaign=cloudwaste"


def _money(v: float | None) -> str:
    return "n/a" if v is None else f"${v:,.2f}"


def cta_lines(source: str) -> list[str]:
    return [
        "Want a human-reviewed cleanup plan for your accounts?",
        f"  Founding audit ($149, refund if we find under $300/month): {_link(AUDIT_URL, source)}",
        f"  Cloud Waste Detector API: {_link(API_URL, source)}",
    ]


def to_text(r: ScanResult, limit: int = 50, source: str = "cli") -> str:
    lines = []
    acct = r.account_id or "unknown account"
    lines.append(f"Cloud Waste Detector scan: {acct}, {len(r.regions)} region(s)")
    lines.append("")
    if not r.findings:
        lines.append("No waste found. Nice and tidy.")
    else:
        lines.append(f"Estimated waste: {_money(r.total_monthly_usd)}/month "
                     f"({_money(r.total_monthly_usd * 12)}/year) across {len(r.findings)} resources")
        lines.append("")
        rows = [("#", "$/month", "Check", "Region", "Resource", "Why")]
        for n, f in enumerate(r.findings[:limit], 1):
            res = f.resource_id + (f" ({f.name})" if f.name else "")
            rows.append((str(n), _money(f.monthly_cost_usd), f.check, f.region,
                         res[:40], f.reason[:70]))
        widths = [max(len(row[c]) for row in rows) for c in range(len(rows[0]))]
        for i, row in enumerate(rows):
            lines.append("  ".join(cell.ljust(widths[c]) if c != 1 else cell.rjust(widths[c])
                                   for c, cell in enumerate(row)).rstrip())
            if i == 0:
                lines.append("  ".join("-" * w for w in widths))
        if len(r.findings) > limit:
            lines.append(f"... and {len(r.findings) - limit} more (use --format json for all)")
    if r.errors:
        lines.append("")
        lines.append("Some checks could not run (missing permission?):")
        for e in r.errors[:10]:
            lines.append(f"  {e['region']} {e['check']}: {e['error']}")
    lines.append("")
    lines.append("Prices are us-east-1 on-demand estimates. Nothing was changed in your account.")
    lines.append("")
    lines.extend(cta_lines(source))
    return "\n".join(lines)


def to_markdown(r: ScanResult, limit: int = 50, source: str = "github-action") -> str:
    out = ["## Cloud Waste Detector", ""]
    if not r.findings:
        out.append("No waste found in " + ", ".join(r.regions) + ".")
    else:
        out.append(f"**Estimated waste: {_money(r.total_monthly_usd)}/month** "
                   f"({_money(r.total_monthly_usd * 12)}/year), {len(r.findings)} resources, "
                   f"{len(r.regions)} region(s).")
        out.append("")
        summary: dict[str, list[float]] = {}
        for f in r.findings:
            s = summary.setdefault(f.check, [0, 0.0])
            s[0] += 1
            s[1] += f.monthly_cost_usd or 0
        out += ["| Check | Count | $/month |", "|---|---:|---:|"]
        for check, (count, cost) in sorted(summary.items(), key=lambda kv: -kv[1][1]):
            out.append(f"| {CHECKS.get(check, check)} | {count} | {_money(cost)} |")
        out += ["", "<details><summary>Top resources</summary>", "",
                "| $/month | Check | Region | Resource | Why |", "|---:|---|---|---|---|"]
        for f in r.findings[:limit]:
            res = f"`{f.resource_id}`" + (f" {f.name}" if f.name else "")
            out.append(f"| {_money(f.monthly_cost_usd)} | {f.check} | {f.region} | {res} | "
                       f"{f.reason.replace('|', '/')} |")
        out += ["", "</details>"]
    if r.errors:
        out += ["", "Checks that could not run: " +
                ", ".join(f"{e['region']}/{e['check']} ({e['error']})" for e in r.errors[:10])]
    out += ["", "_Read-only scan. Prices are us-east-1 on-demand estimates._", "",
            f"Need a reviewed cleanup plan? [Founding audit, $149]({_link(AUDIT_URL, source)}) "
            f"· [Cloud Waste Detector API]({_link(API_URL, source)})"]
    return "\n".join(out)


def to_json(r: ScanResult) -> str:
    return json.dumps(r.to_dict(), indent=2, default=str)
