"""cloudwaste command line."""
from __future__ import annotations

import argparse
import sys

from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

from . import __version__, report
from .scanner import CHECKS, ScanOptions, ScanResult, scan


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cloudwaste",
        description="Find AWS waste (idle EC2, unattached EBS, unused Elastic IPs, old "
                    "snapshots) and rank it by dollars. Read-only; runs locally with your "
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

    sub.add_parser("checks", help="List the checks")
    sub.add_parser("policy", help="Print the minimal read-only IAM policy")
    return p


POLICY = """{
  "Version": "2012-10-17",
  "Statement": [{
    "Sid": "CloudWasteDetectorReadOnly",
    "Effect": "Allow",
    "Action": [
      "ec2:DescribeRegions",
      "ec2:DescribeInstances",
      "ec2:DescribeVolumes",
      "ec2:DescribeAddresses",
      "ec2:DescribeSnapshots",
      "ec2:DescribeImages",
      "cloudwatch:GetMetricStatistics"
    ],
    "Resource": "*"
  }]
}"""


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "checks":
        for k, v in CHECKS.items():
            print(f"{k:16} {v}")
        return 0
    if args.command == "policy":
        print(POLICY)
        return 0
    if args.command == "render":
        import json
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
