import json
from unittest import mock

from cloudwaste import cli, digest
from cloudwaste.scanner import Finding, ScanResult


def _f(rid, cost, check="unattached_ebs", region="us-east-1"):
    return Finding(check=check, region=region, resource_id=rid, resource_type="x",
                   monthly_cost_usd=cost, reason="because <b>&", recommendation="fix it")


def _r(*findings):
    return ScanResult(account_id="123456789012", regions=["us-east-1"],
                      findings=sorted(findings, key=lambda f: -f.monthly_cost_usd),
                      errors=[], scanned_at="2026-12-21T06:00:00+00:00")


PREV = _r(_f("vol-a", 10.0), _f("vol-gone", 40.0))
CUR = _r(_f("vol-a", 10.0), _f("nat-new", 36.5, check="idle_nat_gateway"))


def test_compare():
    ch = digest.compare(CUR, PREV)
    assert [f.resource_id for f in ch.new] == ["nat-new"]
    assert [f.resource_id for f in ch.resolved] == ["vol-gone"]
    assert ch.delta == -3.5
    assert "1 new ($36.50/month)" in ch.summary_line()
    assert "1 cleaned up ($40.00/month saved)" in ch.summary_line()
    assert "down $3.50" in ch.summary_line()
    assert digest.compare(CUR, None).summary_line().startswith("First scan")


def test_slack_payload_shape_and_escaping():
    p = digest.slack_payload(CUR, PREV)
    assert p["blocks"][0]["type"] == "header"
    body = json.dumps(p)
    assert "New this week" in body and "nat-new" in body
    assert "<b>" not in body and "&lt;b&gt;" in body  # mrkdwn escaped
    assert "utm_source=digest" in body
    for b in p["blocks"]:
        if b["type"] == "section":
            assert len(b["text"]["text"]) <= 3000


def test_email_content_escapes_html():
    subject, text, html_body = digest.email_content(CUR, PREV)
    assert subject.endswith("(1 new)")
    assert "nat-new" in text and "<b>" not in html_body.split("because", 1)[1][:10]
    assert "&lt;b&gt;" in html_body


def test_send_slack_posts_json():
    resp = mock.MagicMock(status=200)
    with mock.patch.object(digest.urllib.request, "urlopen") as op:
        op.return_value.__enter__.return_value = resp
        digest.send_slack("https://hooks.slack.com/services/T/B/X", digest.slack_payload(CUR))
    req = op.call_args[0][0]
    assert req.get_method() == "POST" and req.full_url.startswith("https://hooks.slack.com/")
    assert json.loads(req.data)["blocks"][0]["type"] == "header"


def test_send_slack_rejects_http():
    import pytest
    with pytest.raises(ValueError):
        digest.send_slack("http://example.com/hook", {})


def test_send_email_uses_smtp():
    cfg = digest.SmtpConfig(host="smtp.example.com", user="u", password="p", sender="a@b.c")
    with mock.patch.object(digest.smtplib, "SMTP") as smtp:
        digest.send_email(cfg, ["x@y.z"], *digest.email_content(CUR, PREV))
    conn = smtp.return_value.__enter__.return_value
    conn.starttls.assert_called_once()
    conn.login.assert_called_once_with("u", "p")
    msg = conn.send_message.call_args[0][0]
    assert msg["To"] == "x@y.z" and msg.is_multipart()


def test_cli_digest(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    cur, prev = tmp_path / "cur.json", tmp_path / "prev.json"
    cur.write_text(json.dumps(CUR.to_dict()))
    prev.write_text(json.dumps(PREV.to_dict()))
    assert cli.main(["digest", str(cur), "--previous", str(prev)]) == 0
    out = capsys.readouterr().out
    assert "Weekly Waste Watch" in out and "New this week" in out
    assert cli.main(["digest", str(cur), "--print", "slack"]) == 0
    assert json.loads(capsys.readouterr().out)["blocks"]
    # missing previous file is fine (first run)
    assert cli.main(["digest", str(cur), "--previous", str(tmp_path / "nope.json")]) == 0
    with mock.patch.object(digest, "send_slack") as send:
        assert cli.main(["digest", str(cur), "--slack-webhook", "https://hooks.slack.com/x"]) == 0
        send.assert_called_once()
    assert cli.main(["digest", str(cur), "--email-to", "a@b.c"]) == 1  # no SMTP configured
