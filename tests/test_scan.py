import datetime as dt
import json
from unittest import mock

import boto3
import pytest
from moto import mock_aws

from cloudwaste import cli, report, scanner
from cloudwaste.scanner import ScanOptions, scan

REGION = "us-east-1"


@pytest.fixture(autouse=True)
def aws_env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    for var in ("AWS_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(var, raising=False)


def _seed():
    ec2 = boto3.client("ec2", region_name=REGION)
    # unattached gp3 100 GiB -> $8.00
    ec2.create_volume(AvailabilityZone="us-east-1a", Size=100, VolumeType="gp3",
                      TagSpecifications=[{"ResourceType": "volume",
                                          "Tags": [{"Key": "Name", "Value": "old-data"}]}])
    # attached volume (should not be flagged as unattached)
    ami = ec2.describe_images(Owners=["amazon"])["Images"][0]["ImageId"]
    run = ec2.run_instances(ImageId=ami, MinCount=1, MaxCount=1, InstanceType="m5.large")
    iid = run["Instances"][0]["InstanceId"]
    # unused EIP -> $3.65
    ec2.allocate_address(Domain="vpc")
    # used EIP
    alloc = ec2.allocate_address(Domain="vpc")
    ec2.associate_address(InstanceId=iid, AllocationId=alloc["AllocationId"])
    # snapshot of a 50 GiB volume
    vol = ec2.create_volume(AvailabilityZone="us-east-1a", Size=50, VolumeType="gp2")
    snap = ec2.create_snapshot(VolumeId=vol["VolumeId"])
    return ec2, iid, snap["SnapshotId"]


@mock_aws
def test_unattached_ebs_and_eip():
    _seed()
    r = scan(ScanOptions(regions=[REGION], checks=["unattached_ebs", "unused_eip"]))
    kinds = [(f.check, f.monthly_cost_usd) for f in r.findings]
    assert ("unattached_ebs", 8.0) in kinds
    assert ("unattached_ebs", 5.0) in kinds  # the 50 GiB gp2 source volume
    assert kinds.count(("unused_eip", 3.65)) == 1
    assert r.findings[0].monthly_cost_usd == 8.0  # sorted by cost
    assert r.findings[0].name == "old-data"


@mock_aws
def test_old_snapshot_age_cutoff():
    _, _, snap_id = _seed()
    r = scan(ScanOptions(regions=[REGION], checks=["old_snapshot"]))
    assert snap_id not in {f.resource_id for f in r.findings}  # brand new snapshot
    future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=200)
    with mock.patch.object(scanner, "_now", return_value=future):
        r = scan(ScanOptions(regions=[REGION], checks=["old_snapshot"]))
    # moto also returns its built-in AMI snapshots as "self"; look at ours only
    ours = [f for f in r.findings if f.resource_id == snap_id]
    assert len(ours) == 1
    assert ours[0].monthly_cost_usd == 2.5  # 50 GiB * $0.05


@mock_aws
def test_idle_ec2(monkeypatch):
    _seed()
    monkeypatch.setattr(scanner, "_avg_cpu", lambda cw, iid, days: (1.2, 3.0))
    future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)
    real_now = scanner._now
    with mock.patch.object(scanner, "_now", return_value=future):
        r = scan(ScanOptions(regions=[REGION], checks=["idle_ec2"]))
    assert scanner._now is real_now
    assert len(r.findings) == 1
    f = r.findings[0]
    assert f.details["instance_type"] == "m5.large"
    assert f.monthly_cost_usd == round(0.096 * 730, 2)


@mock_aws
def test_busy_ec2_not_flagged(monkeypatch):
    _seed()
    monkeypatch.setattr(scanner, "_avg_cpu", lambda cw, iid, days: (40.0, 90.0))
    future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)
    with mock.patch.object(scanner, "_now", return_value=future):
        r = scan(ScanOptions(regions=[REGION], checks=["idle_ec2"]))
    assert r.findings == []


@mock_aws
def test_stopped_ec2():
    ec2, iid, _ = _seed()
    ec2.stop_instances(InstanceIds=[iid])
    r = scan(ScanOptions(regions=[REGION], checks=["stopped_ec2"]))
    assert len(r.findings) == 1 and r.findings[0].resource_id == iid


@mock_aws
def test_reports_and_cli(tmp_path, capsys):
    _seed()
    r = scan(ScanOptions(regions=[REGION]))
    txt = report.to_text(r)
    assert "Estimated waste" in txt and "cloudwastedetector.pages.dev/audit" in txt
    md = report.to_markdown(r)
    assert md.startswith("## Cloud Waste Detector") and "| Check |" in md
    data = json.loads(report.to_json(r))
    assert data["total_monthly_waste_usd"] == r.total_monthly_usd

    out = tmp_path / "r.json"
    code = cli.main(["scan", "-r", REGION, "-f", "json", "-o", str(out), "--quiet"])
    assert code == 0 and json.loads(out.read_text())["finding_count"] >= 3
    code = cli.main(["scan", "-r", REGION, "--fail-over", "1", "--quiet"])
    assert code == 2


@mock_aws
def test_all_regions_lists_regions():
    r = scan(ScanOptions(all_regions=True, checks=["unused_eip"]))
    assert REGION in r.regions and len(r.regions) > 5


def test_mcp_tool_registered():
    pytest.importorskip("mcp")
    import asyncio

    from cloudwaste import mcp_server
    tools = asyncio.run(mcp_server.server.list_tools())
    names = {t.name for t in tools}
    assert {"scan_aws_waste", "list_waste_checks"} <= names
    scan_tool = next(t for t in tools if t.name == "scan_aws_waste")
    assert scan_tool.annotations.read_only_hint is True


@mock_aws
def test_render_roundtrip(tmp_path, capsys):
    _seed()
    out = tmp_path / "r.json"
    cli.main(["scan", "-r", REGION, "-f", "json", "-o", str(out), "--quiet"])
    capsys.readouterr()
    assert cli.main(["render", str(out)]) == 0
    md = capsys.readouterr().out
    assert "## Cloud Waste Detector" in md and "unattached" in md.lower()
