"""The minimal read-only IAM policy the scanner needs."""
import json

ACTIONS = [
    "ec2:DescribeRegions",
    "ec2:DescribeInstances",
    "ec2:DescribeVolumes",
    "ec2:DescribeAddresses",
    "ec2:DescribeSnapshots",
    "ec2:DescribeImages",
    "ec2:DescribeNatGateways",
    "elasticloadbalancing:DescribeLoadBalancers",
    "elasticloadbalancing:DescribeTargetGroups",
    "elasticloadbalancing:DescribeTargetHealth",
    "rds:DescribeDBInstances",
    "logs:DescribeLogGroups",
    "cloudwatch:GetMetricStatistics",
]

POLICY = {"Version": "2012-10-17", "Statement": [{
    "Sid": "CloudWasteDetectorReadOnly", "Effect": "Allow", "Action": ACTIONS, "Resource": "*"}]}


def policy_json() -> str:
    return json.dumps(POLICY, indent=2)
