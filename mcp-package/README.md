# Cloud Waste Detector MCP server

<!-- mcp-name: io.github.vikasnarayantripathi/cloud-waste-detector -->

Ask Claude, Cursor or any MCP client "how much am I wasting on AWS?" and get a ranked list of
idle EC2 and RDS, idle NAT Gateways and load balancers, unattached or gp2 EBS volumes,
unused Elastic IPs, old snapshots and AMIs, and log groups that never expire, with an
estimated monthly dollar figure for each.

- **Read-only.** Only `Describe*` and `GetMetricStatistics` calls. Nothing is changed.
- **Local.** Runs on your machine with your existing AWS credentials (`aws configure`,
  `aws sso login` or `AWS_PROFILE`). Keys are never sent anywhere except AWS itself.

## Add it to your client

```json
{
  "mcpServers": {
    "cloud-waste-detector": {
      "command": "uvx",
      "args": ["cloud-waste-detector-mcp"],
      "env": { "AWS_PROFILE": "default" }
    }
  }
}
```

Full docs: https://github.com/vikasnarayantripathi/cloudwaste
