# cloudwaste: find AWS waste, ranked by dollars

Free, open-source and **read-only**. One scanner, three ways to run it:

| | Use it for | Get it |
|---|---|---|
| **CLI** | A quick look at your account from the terminal | `pip install cloud-waste-detector` |
| **MCP server** | Ask Claude, Cursor or any AI assistant about your AWS waste | `uvx cloud-waste-detector-mcp` |
| **GitHub Action** | A weekly scan in CI, with a report in the job summary and Slack | `uses: vikasnarayantripathi/cloudwaste@v1` |
| **Weekly Waste Watch** | A weekly Slack or email digest: what is new, what got cleaned up | `cloudwaste digest` |

It finds:

| Check | What it flags | How cost is estimated |
|---|---|---|
| `idle_ec2` | Running instances with average CPU under 5% for 14 days | On-demand hourly price × 730 |
| `stopped_ec2` | Stopped instances still paying for EBS volumes | Attached EBS storage price |
| `unattached_ebs` | EBS volumes not attached to anything | GB, IOPS and throughput price |
| `unused_eip` | Elastic IPs not associated with anything | $0.005/hour public IPv4 |
| `old_snapshot` | Your snapshots older than 90 days (not used by your AMIs) | $0.05/GB-month |
| `idle_nat_gateway` | NAT Gateways that moved under 1 GB in 14 days | $0.045/hour + its public IPv4 |
| `idle_load_balancer` | ALB/NLB/Classic load balancers with no targets or no traffic in 14 days | Hourly price (capacity units extra) |
| `idle_rds` | RDS instances with zero connections in 14 days, or stopped but still paying for storage | Instance hourly price (×2 Multi-AZ) + storage |
| `gp2_to_gp3` | In-use gp2 volumes; gp3 with the same IOPS and throughput is cheaper | The monthly difference |
| `old_ami` | Your AMIs older than 180 days that no instance in the region uses | Their snapshot storage (upper bound) |
| `log_no_retention` | CloudWatch log groups over 1 GB set to "never expire" | $0.03/GB-month, growing every month |

Example output (illustrative numbers):

```
$ cloudwaste scan --all-regions
Cloud Waste Detector scan: 123456789012, 17 region(s)

Estimated waste: $1,284.70/month ($15,416.40/year) across 23 resources

#    $/month  Check           Region      Resource                         Why
---  -------  --------------  ----------  -------------------------------  ---------------------------------------------
1    $280.32  idle_ec2        us-east-1   i-0abc123 (old-staging)          m5.xlarge, average CPU 0.8% (peak 3.1%) over 14 days
2     $80.00  unattached_ebs  eu-west-1   vol-0def456 (db-backup)          1000 GiB gp3 volume, not attached
...
```

## Your keys stay with you

- The scanner runs **on your machine or your CI runner** and talks straight to AWS with the
  credentials you already have. Nothing is uploaded to us or anyone else.
- It only makes `Describe*` (EC2, ELB, RDS, CloudWatch Logs) and
  `cloudwatch:GetMetricStatistics` calls. It cannot change or
  delete anything. Run `cloudwaste policy` to print the exact IAM policy
  ([iam/policy.json](iam/policy.json)).
- In GitHub Actions use OIDC ([iam/github-oidc-role.yaml](iam/github-oidc-role.yaml)), so no
  AWS keys are stored in GitHub at all.

## CLI

```bash
pip install cloud-waste-detector          # Python 3.10+

cloudwaste scan                            # your default region
cloudwaste scan -r us-east-1 -r eu-west-1  # specific regions
cloudwaste scan --all-regions --profile prod
cloudwaste scan --format json -o waste.json
cloudwaste scan --format markdown          # paste into a ticket or Slack
cloudwaste scan --fail-over 200            # exit code 2 if waste > $200/month
cloudwaste scan --role-arn arn:aws:iam::111122223333:role/CloudWasteDetectorReadOnly \
                --external-id <id>         # scan another account through a read-only role
cloudwaste checks                          # list checks
cloudwaste policy                          # print the minimal IAM policy
```

Tune the thresholds with `--idle-cpu 10`, `--idle-days 30`, `--snapshot-days 180`,
`--ami-days 365` and `--log-min-gb 5`, or run only some checks with
`--check unattached_ebs --check gp2_to_gp3`.

## Weekly Waste Watch (Slack and email digest)

Save each scan as JSON and let `cloudwaste digest` tell you what changed since last week:

```bash
cloudwaste scan --all-regions -f json -o this-week.json
cloudwaste digest this-week.json --previous last-week.json \
  --slack-webhook "$SLACK_WEBHOOK_URL"          # a Slack incoming webhook
cloudwaste digest this-week.json --previous last-week.json --email-to ops@example.com
cloudwaste digest this-week.json --print slack   # preview the Slack message as JSON
```

The digest shows the total, the resources that are **new this week**, what got **cleaned up**,
the biggest items and a per-check breakdown. Email uses your own SMTP server, set with
`CLOUDWASTE_SMTP_HOST`, `CLOUDWASTE_SMTP_PORT` (587), `CLOUDWASTE_SMTP_USER`,
`CLOUDWASTE_SMTP_PASSWORD` and `CLOUDWASTE_SMTP_FROM`.

The GitHub Action below does all of this for you every Monday, keeping last week's report
in the Actions cache.

## MCP server (Claude, Cursor, Windsurf, VS Code)

Add this to your client's MCP config (Claude Desktop: `claude_desktop_config.json`; Cursor:
`~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "cloud-waste-detector": {
      "command": "uvx",
      "args": ["cloud-waste-detector-mcp"],
      "env": { "AWS_PROFILE": "default", "AWS_REGION": "us-east-1" }
    }
  }
}
```

Claude Code: `claude mcp add cloud-waste-detector -- uvx cloud-waste-detector-mcp`

Then ask: *"Scan my AWS account for waste in all regions and tell me what to clean up first."*

Tools: `scan_aws_waste` (read-only, marked with `readOnlyHint`) and `list_waste_checks`.

## GitHub Action

1. Deploy [iam/github-oidc-role.yaml](iam/github-oidc-role.yaml) in CloudFormation with your
   repo name (`owner/name`). Copy the `RoleArn` output.
2. Add a workflow:

```yaml
name: AWS waste scan
on:
  schedule: [{ cron: "0 6 * * 1" }]   # every Monday
  workflow_dispatch:
permissions:
  id-token: write
  contents: read
jobs:
  scan:
    runs-on: ubuntu-latest
    steps:
      - uses: aws-actions/configure-aws-credentials@v4
        with:
          role-to-assume: arn:aws:iam::123456789012:role/CloudWasteDetectorGitHubReadOnly
          aws-region: us-east-1
      - uses: vikasnarayantripathi/cloudwaste@v1
        with:
          all-regions: "true"
          fail-over: "500"
          slack-webhook: ${{ secrets.SLACK_WEBHOOK_URL }}   # optional weekly digest
```

| Input | Default | Meaning |
|---|---|---|
| `regions` | credentials region | Comma separated regions |
| `all-regions` | `false` | Scan every enabled region |
| `checks` | all | Comma separated subset of checks |
| `idle-cpu` | `5` | Idle CPU threshold, percent |
| `snapshot-days` | `90` | Snapshot age limit |
| `fail-over` | empty | Fail the job above this monthly USD |
| `summary` | `true` | Write the Markdown report to the job summary |
| `slack-webhook` | empty | Slack incoming webhook (from a secret) for the weekly digest |
| `compare-previous` | `true` | Cache the report and show what changed since the last run |

Outputs: `monthly-waste`, `finding-count`, `report-path` (full JSON).

## Notes on the numbers

Costs are estimates from us-east-1 on-demand list prices. Other regions, Savings Plans,
Reserved Instances and discounts change the real figure, so treat the ranking as "where to
look first". Snapshot costs use the full snapshot size when AWS reports it, otherwise the
source volume size (an upper bound).

## Want more than a scan?

- **Founding audit, $149:** we run the scan across your accounts, review every finding by hand
  and send a prioritised cleanup plan. Refund if we find under $300/month of waste.
  [cloudwastedetector.pages.dev/audit](https://cloudwastedetector.pages.dev/audit?utm_source=github&utm_medium=oss&utm_campaign=cloudwaste)
- **Cloud Waste Detector API** for scans from your own tools:
  [on RapidAPI](https://rapidapi.com/quimztech-solutions-baselayer-quimztech-solutions-baselayer-default/api/cloud-waste-detector1?utm_source=github&utm_medium=oss&utm_campaign=cloudwaste)

## Development

```bash
pip install -e ".[dev,mcp]"
pytest -q            # uses moto, no real AWS account needed
```

MIT licensed. Issues and pull requests welcome.

<!-- mcp-name: io.github.vikasnarayantripathi/cloud-waste-detector -->
