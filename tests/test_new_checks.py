import datetime as dt
from unittest import mock

import boto3
import pytest
from moto import mock_aws

from cloudwaste import pricing, scanner
from cloudwaste.scanner import ScanOptions, scan

REGION = "us-east-1"
FUTURE = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=400)


@pytest.fixture(autouse=True)
def aws_env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    for var in ("AWS_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(var, raising=False)


def _scan(check, metric=None, **kw):
    """Scan one check 'in the future' so new resources are old enough, with fake metrics."""
    patches = [mock.patch.object(scanner, "_now", return_value=FUTURE)]
    if metric is not None:
        patches.append(mock.patch.object(scanner, "_metric_total", side_effect=metric))
    for p in patches:
        p.start()
    try:
        return scan(ScanOptions(regions=[REGION], checks=[check], **kw))
    finally:
        for p in patches:
            p.stop()


def _vpc():
    ec2 = boto3.client("ec2", region_name=REGION)
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    a = ec2.create_subnet(VpcId=vpc, CidrBlock="10.0.1.0/24", AvailabilityZone="us-east-1a")
    b = ec2.create_subnet(VpcId=vpc, CidrBlock="10.0.2.0/24", AvailabilityZone="us-east-1b")
    return ec2, vpc, a["Subnet"]["SubnetId"], b["Subnet"]["SubnetId"]


@mock_aws
def test_idle_nat_gateway():
    ec2, _, sub, _ = _vpc()
    eip = ec2.allocate_address(Domain="vpc")["AllocationId"]
    nat = ec2.create_nat_gateway(SubnetId=sub, AllocationId=eip)["NatGateway"]["NatGatewayId"]
    r = _scan("idle_nat_gateway", metric=lambda *a, **k: 1024 ** 2)  # 1 MB each way
    assert [f.resource_id for f in r.findings] == [nat]
    assert r.findings[0].monthly_cost_usd == round(0.045 * 730 + 0.005 * 730, 2)
    busy = _scan("idle_nat_gateway", metric=lambda *a, **k: 50 * 1024 ** 3)
    assert busy.findings == []


@mock_aws
def test_idle_load_balancer_no_targets_and_no_traffic():
    ec2, vpc, a, b = _vpc()
    elbv2 = boto3.client("elbv2", region_name=REGION)
    empty = elbv2.create_load_balancer(Name="empty-alb", Subnets=[a, b])["LoadBalancers"][0]
    used = elbv2.create_load_balancer(Name="used-alb", Subnets=[a, b])["LoadBalancers"][0]
    tg = elbv2.create_target_group(Name="tg", Protocol="HTTP", Port=80, VpcId=vpc,
                                   TargetType="ip")["TargetGroups"][0]
    elbv2.create_listener(LoadBalancerArn=used["LoadBalancerArn"], Protocol="HTTP", Port=80,
                          DefaultActions=[{"Type": "forward",
                                           "TargetGroupArn": tg["TargetGroupArn"]}])
    elbv2.register_targets(TargetGroupArn=tg["TargetGroupArn"], Targets=[{"Id": "10.0.1.10"}])
    elb = boto3.client("elb", region_name=REGION)
    elb.create_load_balancer(LoadBalancerName="old-clb", AvailabilityZones=["us-east-1a"],
                             Listeners=[{"Protocol": "HTTP", "LoadBalancerPort": 80,
                                         "InstancePort": 80}])

    r = _scan("idle_load_balancer", metric=lambda *a, **k: 12345.0)  # used-alb has traffic
    assert r.errors == []
    found = {f.resource_id: f for f in r.findings}
    assert set(found) == {"empty-alb", "old-clb"}
    assert found["empty-alb"].monthly_cost_usd == round(0.0225 * 730, 2)
    assert found["old-clb"].monthly_cost_usd == round(0.025 * 730, 2)

    r = _scan("idle_load_balancer", metric=lambda *a, **k: None)  # no traffic at all
    assert {f.resource_id for f in r.findings} == {"empty-alb", "used-alb", "old-clb"}


@mock_aws
def test_idle_and_stopped_rds():
    rds = boto3.client("rds", region_name=REGION)
    for name in ("idle-db", "busy-db", "stopped-db"):
        rds.create_db_instance(DBInstanceIdentifier=name, DBInstanceClass="db.t3.medium",
                               Engine="postgres", AllocatedStorage=100, StorageType="gp2",
                               MasterUsername="u", MasterUserPassword="password123")
    rds.stop_db_instance(DBInstanceIdentifier="stopped-db")

    def conns(cw, ns, metric, dims, days, stat="Sum"):
        return 0.0 if dims[0]["Value"] == "idle-db" else 7.0

    r = _scan("idle_rds", metric=conns)
    found = {f.resource_id: f for f in r.findings}
    assert set(found) == {"idle-db", "stopped-db"}
    assert found["idle-db"].monthly_cost_usd == round(0.068 * 730 + 100 * 0.115, 2)
    assert found["stopped-db"].monthly_cost_usd == round(100 * 0.115, 2)


@mock_aws
def test_gp2_to_gp3():
    ec2 = boto3.client("ec2", region_name=REGION)
    ami = ec2.describe_images(Owners=["amazon"])["Images"][0]["ImageId"]
    iid = ec2.run_instances(ImageId=ami, MinCount=1, MaxCount=1,
                            InstanceType="t3.micro")["Instances"][0]["InstanceId"]
    vol = ec2.create_volume(AvailabilityZone="us-east-1a", Size=500, VolumeType="gp2")
    ec2.attach_volume(VolumeId=vol["VolumeId"], InstanceId=iid, Device="/dev/sdf")
    ec2.create_volume(AvailabilityZone="us-east-1a", Size=500, VolumeType="gp2")  # unattached
    r = scan(ScanOptions(regions=[REGION], checks=["gp2_to_gp3"]))
    ours = [f for f in r.findings if f.resource_id == vol["VolumeId"]]
    assert len(ours) == 1
    # 500 GiB gp2 = $50; gp3 500 GiB + 1500 IOPS (free) + 250 MiB/s = $40 + $5 = $45
    assert ours[0].monthly_cost_usd == 5.0
    assert all(f.details["attached_to"] for f in r.findings)


def test_gp2_to_gp3_math():
    assert pricing.gp2_to_gp3_savings(100)[0] == 2.0       # $10 -> $8
    saving, iops, tput = pricing.gp2_to_gp3_savings(2000)  # 6000 IOPS baseline
    assert (iops, tput) == (6000, 250)
    assert saving == round(200 - (160 + 15 + 5), 2)


@mock_aws
def test_old_ami_unused_only():
    ec2 = boto3.client("ec2", region_name=REGION)
    base = ec2.describe_images(Owners=["amazon"])["Images"][0]["ImageId"]
    iid = ec2.run_instances(ImageId=base, MinCount=1, MaxCount=1,
                            InstanceType="t3.micro")["Instances"][0]["InstanceId"]
    unused = ec2.create_image(InstanceId=iid, Name="old-golden")["ImageId"]
    used = ec2.create_image(InstanceId=iid, Name="still-used")["ImageId"]
    ec2.run_instances(ImageId=used, MinCount=1, MaxCount=1, InstanceType="t3.micro")
    r = _scan("old_ami")
    ids = {f.resource_id for f in r.findings}
    assert unused in ids and used not in ids
    assert not _ami_findings_now()


def _ami_findings_now():
    return scan(ScanOptions(regions=[REGION], checks=["old_ami"])).findings


@mock_aws
def test_log_no_retention():
    logs = boto3.client("logs", region_name=REGION)
    logs.create_log_group(logGroupName="/app/forever")
    logs.create_log_group(logGroupName="/app/kept")
    logs.put_retention_policy(logGroupName="/app/kept", retentionInDays=30)
    logs.create_log_group(logGroupName="/app/tiny")
    groups = [
        {"logGroupName": "/app/forever", "storedBytes": 200 * 1024 ** 3},
        {"logGroupName": "/app/kept", "storedBytes": 500 * 1024 ** 3, "retentionInDays": 30},
        {"logGroupName": "/app/tiny", "storedBytes": 10 * 1024 ** 2},
    ]
    fake = mock.Mock()
    fake.get_paginator.return_value.paginate.return_value = [{"logGroups": groups}]
    found = scanner.check_log_no_retention(REGION, fake, ScanOptions())
    assert [f.resource_id for f in found] == ["/app/forever"]
    assert found[0].monthly_cost_usd == 6.0  # 200 GB * $0.03
    # and the real client path runs without errors against moto
    r = scan(ScanOptions(regions=[REGION], checks=["log_no_retention"]))
    assert r.errors == []


@mock_aws
def test_full_scan_runs_every_check_cleanly():
    r = scan(ScanOptions(regions=[REGION]))
    assert r.errors == []


def test_policy_covers_all_services():
    from cloudwaste.policy import ACTIONS
    for needed in ("ec2:DescribeNatGateways", "rds:DescribeDBInstances",
                   "logs:DescribeLogGroups", "elasticloadbalancing:DescribeTargetHealth"):
        assert needed in ACTIONS
    assert len(scanner.CHECKS) == 11
