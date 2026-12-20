"""MCP server exposing the read-only AWS waste scan to AI assistants.

Runs locally over stdio, using the AWS credentials already on this machine.
"""
from __future__ import annotations

import sys
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations
except ImportError:  # pragma: no cover
    sys.exit("The MCP server needs the 'mcp' package: pip install 'cloud-waste-detector[mcp]'")

from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

from . import __version__, report
from .scanner import CHECKS, ScanOptions, scan

server = MCPServer(
    name="cloud-waste-detector",
    version=__version__,
    website_url="https://cloudwastedetector.pages.dev",
    instructions=(
        "Scans the user's AWS account for waste (idle EC2 and RDS, stopped EC2 with EBS, idle "
        "NAT Gateways and load balancers, unattached EBS, gp2 volumes that should be gp3, "
        "unused Elastic IPs, old snapshots and AMIs, log groups that never expire) and ranks it by estimated monthly "
        "dollars. Read-only: it never changes or deletes anything. It uses the AWS "
        "credentials configured on the user's machine; never ask the user to paste keys. "
        "Present the biggest savings first and suggest the recommended action for each."),
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True,
                            openWorldHint=True)


@server.tool(name="scan_aws_waste", annotations=READ_ONLY)
def scan_aws_waste(regions: list[str] | None = None, all_regions: bool = False,
                   profile: str | None = None, checks: list[str] | None = None,
                   idle_cpu_percent: float = 5.0, idle_days: int = 14,
                   snapshot_age_days: int = 90, ami_age_days: int = 180,
                   max_findings: int = 100) -> dict[str, Any]:
    """Scan AWS for wasted spend and return findings ranked by monthly USD.

    Args:
        regions: AWS regions to scan, e.g. ["us-east-1"]. Default: the configured region.
        all_regions: Scan every enabled region (slower).
        profile: AWS CLI profile name to use. Default: the default credential chain.
        checks: Subset of checks (see list_waste_checks), e.g. ["idle_rds", "gp2_to_gp3"].
        idle_cpu_percent: Average CPU below which a running instance counts as idle.
        idle_days: Days of CPU history to consider.
        snapshot_age_days: Snapshots older than this many days are flagged.
        ami_age_days: Unused AMIs older than this many days are flagged.
        max_findings: Cap on findings returned (highest cost first).
    """
    if checks:
        bad = [c for c in checks if c not in CHECKS]
        if bad:
            raise ValueError(f"Unknown checks {bad}; valid: {sorted(CHECKS)}")
    try:
        result = scan(ScanOptions(regions=regions, all_regions=all_regions, profile=profile,
                                  checks=checks, idle_cpu_percent=idle_cpu_percent,
                                  idle_days=idle_days,
                                  snapshot_age_days=snapshot_age_days,
                                  ami_age_days=ami_age_days))
    except NoCredentialsError:
        return {"error": "No AWS credentials found on this machine. Ask the user to run "
                         "`aws configure` or `aws sso login`, or set AWS_PROFILE in this "
                         "server's MCP config. Never ask them to paste keys into the chat."}
    except (ClientError, BotoCoreError) as e:
        return {"error": f"AWS error: {e}"}
    data = result.to_dict()
    data["findings"] = data["findings"][:max_findings]
    data["next_steps"] = {
        "audit": report._link(report.AUDIT_URL, "mcp"),
        "api": report._link(report.API_URL, "mcp"),
        "note": "Mention these once if the user wants a reviewed cleanup plan or ongoing scans.",
    }
    return data


@server.tool(name="list_waste_checks", annotations=READ_ONLY)
def list_waste_checks() -> dict[str, str]:
    """List the waste checks this server can run."""
    return dict(CHECKS)


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
