"""cloudwaste command line."""
from __future__ import annotations

import argparse
import json
import os
import sys

from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

from . import __version__, report
from .policy import policy_json
from .scanner import CHECKS, ScanOptions, ScanResult, scan


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cloudwaste",
        description="Find AWS waste (idle EC2, RDS, NAT Gateways and load balancers, "
                    "unattached EBS, gp2 volumes, unused Elastic IPs, old snapshots and AMIs, "
                    "log groups with no retention) and rank it by dollars. Read-only; runs locally with your "
                    "own AWS credentials.")
    p.add_argument("--version", action="version", version=f"cloudwaste {__version__}")
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("scan", help="Scan an AWS account")
    s.add_argument("-r", "--region", action="append", dest="regions",
                   help="Region to scan (repeatable). Default: your configured region.")
    s.add_argument("-a", "--all-regions", action="store_true", help="Scan every enabled region")
    s.add_argument("--profile", help="AWS CLI profile to use")
    s.add_argument("--role-arn", help="Assume this read-only role first (cross-account)")
    s.add_argument("--external-id", help="External ID for --role-arn")
    s.add_argument("--check", action="append", dest="checks", choices=sorted(CHECKS),
                   help="Only run these checks (repeatable)")
    s.add_argument("--idle-cpu", type=float, default=5.0,
                   help="Average CPU %% below which a running instance is idle (default 5)")
    s.add_argument("--idle-days", type=int, default=14,
                   help="Days of CPU history to look at (default 14)")
    s.add_argument("--snapshot-days", type=int, default=90,
                   help="Snapshots older than this are flagged (default 90)")
    s.add_argument("--ami-days", type=int, default=180,
                   help="Unused AMIs older than this are flagged (default 180)")
    s.add_argument("--log-min-gb", type=float, default=1.0,
                   help="Only flag never-expiring log groups above this size (default 1 GB)")
    s.add_argument("-f", "--format", choices=["text", "json", "markdown"], default="text")
    s.add_argument("-o", "--output", help="Write the report to this file")
    s.add_argument("--limit", type=int, default=50, help="Rows to show in text/markdown")
    s.add_argument("--fail-over", type=float, metavar="USD",
                   help="Exit with code 2 if monthly waste is above this amount (for CI)")
    s.add_argument("--quiet", action="store_true", help="No progress messages")

    rd = sub.add_parser("render", help="Re-render a saved JSON report")
    rd.add_argument("report", help="Path to a JSON report from `scan --format json`")
    rd.add_argument("-f", "--format", choices=["text", "markdown"], default="markdown")
    rd.add_argument("--limit", type=int, default=50)
    rd.add_argument("--source", default="cli", help=argparse.SUPPRESS)

    dg = sub.add_parser("digest", help="Weekly Waste Watch: send a saved report to Slack/email")
    dg.add_argument("report", help="Path to a JSON report from `scan --format json`")
    dg.add_argument("--previous", help="Last week's JSON report, to show what is new or fixed")
    dg.add_argument("--slack-webhook", default=os.environ.get("SLACK_WEBHOOK_URL"),
                    help="Slack incoming webhook URL (default: $SLACK_WEBHOOK_URL)")
    dg.add_argument("--email-to", action="append", default=[],
                    help="Email recipient (repeatable). SMTP settings come from "
                         "CLOUDWASTE_SMTP_HOST/_PORT/_USER/_PASSWORD/_FROM")
    dg.add_argument("--print", dest="print_format", choices=["text", "slack", "html"],
                    help="Print the digest instead of (or as well as) sending it")
    dg.add_argument("--source", default="digest", help=argparse.SUPPRESS)

    sub.add_parser("checks", help="List the checks")
    sub.add_parser("policy", help="Print the minimal read-only IAM policy")
    return p




def _load(path: str) -> ScanResult:
    with open(path, encoding="utf-8") as fh:
        return ScanResult.from_dict(json.load(fh))


def _digest(args) -> int:
    from . import digest
    current = _load(args.report)
    previous = None
    if args.previous and os.path.exists(args.previous):
        previous = _load(args.previous)
    sent = False
    if args.print_format == "slack":
        print(json.dumps(digest.slack_payload(current, previous, args.source), indent=2))
    elif args.print_format in ("text", "html"):
        _, text, html_body = digest.email_content(current, previous, args.source)
        print(text if args.print_format == "text" else html_body)
    if args.slack_webhook:
        digest.send_slack(args.slack_webhook, digest.slack_payload(current, previous, args.source))
        print("Sent to Slack.", file=sys.stderr)
        sent = True
    if args.email_to:
        cfg = digest.SmtpConfig.from_env()
        if not cfg:
            print("Set CLOUDWASTE_SMTP_HOST (and _USER/_PASSWORD/_FROM) to send email.",
                  file=sys.stderr)
            return 1
        subject, text, html_body = digest.email_content(current, previous, args.source)
        digest.send_email(cfg, args.email_to, subject, text, html_body)
        print(f"Emailed {len(args.email_to)} recipient(s).", file=sys.stderr)
        sent = True
    if not sent and not args.print_format:
        print(digest.email_content(current, previous, args.source)[1])
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "checks":
        for k, v in CHECKS.items():
            print(f"{k:20} {v}")
        return 0
    if args.command == "policy":
        print(policy_json())
        return 0
    if args.command == "digest":
        return _digest(args)
    if args.command == "render":
        with open(args.report, encoding="utf-8") as fh:
            result = ScanResult.from_dict(json.load(fh))
        if args.format == "markdown":
            print(report.to_markdown(result, limit=args.limit, source=args.source))
        else:
            print(report.to_text(result, limit=args.limit, source=args.source))
        return 0
    if args.command != "scan":
        build_parser().print_help()
        return 0

    opts = ScanOptions(regions=args.regions, all_regions=args.all_regions,
                       profile=args.profile, role_arn=args.role_arn,
                       external_id=args.external_id, idle_cpu_percent=args.idle_cpu,
                       idle_days=args.idle_days, snapshot_age_days=args.snapshot_days,
                       ami_age_days=args.ami_days, log_min_gb=args.log_min_gb,
                       checks=args.checks)
    progress = None if args.quiet else (lambda reg: print(f"Scanning {reg}...", file=sys.stderr))
    try:
        result = scan(opts, progress=progress)
    except NoCredentialsError:
        print("No AWS credentials found. Run `aws configure` or `aws sso login`, "
              "or set AWS_PROFILE.", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1

    if args.format == "json":
        text = report.to_json(result)
    elif args.format == "markdown":
        text = report.to_markdown(result, limit=args.limit, source="cli")
    else:
        text = report.to_text(result, limit=args.limit)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    else:
        print(text)

    if args.fail_over is not None and result.total_monthly_usd > args.fail_over:
        print(f"Monthly waste ${result.total_monthly_usd:,.2f} is above "
              f"--fail-over ${args.fail_over:,.2f}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
