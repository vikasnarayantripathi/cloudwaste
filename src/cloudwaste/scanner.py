"""Read-only AWS waste scanner.

Every call here is a Describe*/Get* call. Nothing is created, changed or deleted,
and credentials never leave the machine: boto3 talks straight to AWS.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from . import pricing

BOTO_CONFIG = Config(retries={"max_attempts": 8, "mode": "adaptive"},
                     user_agent_extra="cloudwaste-cli")

CHECKS = {
    "idle_ec2": "Running EC2 instances with low average CPU",
    "stopped_ec2": "Stopped EC2 instances that still pay for their EBS volumes",
    "unattached_ebs": "EBS volumes not attached to any instance",
    "unused_eip": "Elastic IPs not associated with anything",
    "old_snapshot": "EBS snapshots older than the age limit",
}


@dataclass
class Finding:
    check: str
    region: str
    resource_id: str
    resource_type: str
    monthly_cost_usd: float | None
    reason: str
    recommendation: str
    name: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScanOptions:
    regions: list[str] | None = None
    all_regions: bool = False
    profile: str | None = None
    role_arn: str | None = None
    external_id: str | None = None
    idle_cpu_percent: float = 5.0
    idle_days: int = 14
    snapshot_age_days: int = 90
    checks: list[str] | None = None


@dataclass
class ScanResult:
    account_id: str | None
    regions: list[str]
    findings: list[Finding]
    errors: list[dict[str, str]]
    scanned_at: str

    @property
    def total_monthly_usd(self) -> float:
        return round(sum(f.monthly_cost_usd or 0 for f in self.findings), 2)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ScanResult":
        return cls(account_id=d.get("account_id"), regions=d.get("regions", []),
                   findings=[Finding(**f) for f in d.get("findings", [])],
                   errors=d.get("errors", []), scanned_at=d.get("scanned_at", ""))

    def to_dict(self) -> dict[str, Any]:
        by_check: dict[str, dict[str, float]] = {}
        for f in self.findings:
            b = by_check.setdefault(f.check, {"count": 0, "monthly_cost_usd": 0.0})
            b["count"] += 1
            b["monthly_cost_usd"] = round(b["monthly_cost_usd"] + (f.monthly_cost_usd or 0), 2)
        return {
            "account_id": self.account_id,
            "regions": self.regions,
            "scanned_at": self.scanned_at,
            "total_monthly_waste_usd": self.total_monthly_usd,
            "total_yearly_waste_usd": round(self.total_monthly_usd * 12, 2),
            "finding_count": len(self.findings),
            "by_check": by_check,
            "findings": [f.to_dict() for f in self.findings],
            "errors": self.errors,
            "pricing_note": "Estimates from us-east-1 on-demand list prices; actual cost varies.",
        }


def _name_tag(tags: list[dict] | None) -> str | None:
    for t in tags or []:
        if t.get("Key") == "Name":
            return t.get("Value")
    return None


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def make_session(opts: ScanOptions) -> boto3.Session:
    base = boto3.Session(profile_name=opts.profile) if opts.profile else boto3.Session()
    if not opts.role_arn:
        return base
    params = {"RoleArn": opts.role_arn, "RoleSessionName": "cloudwaste-scan",
              "DurationSeconds": 3600}
    if opts.external_id:
        params["ExternalId"] = opts.external_id
    creds = base.client("sts", config=BOTO_CONFIG).assume_role(**params)["Credentials"]
    return boto3.Session(aws_access_key_id=creds["AccessKeyId"],
                         aws_secret_access_key=creds["SecretAccessKey"],
                         aws_session_token=creds["SessionToken"],
                         region_name=base.region_name)


def resolve_regions(session: boto3.Session, opts: ScanOptions) -> list[str]:
    if opts.regions:
        return list(dict.fromkeys(opts.regions))
    if opts.all_regions:
        ec2 = session.client("ec2", region_name=session.region_name or "us-east-1",
                             config=BOTO_CONFIG)
        resp = ec2.describe_regions(Filters=[{"Name": "opt-in-status",
                                              "Values": ["opt-in-not-required", "opted-in"]}])
        return sorted(r["RegionName"] for r in resp["Regions"])
    return [session.region_name or "us-east-1"]


# --- individual checks -------------------------------------------------------

def _volumes(ec2) -> list[dict]:
    out = []
    for page in ec2.get_paginator("describe_volumes").paginate():
        out.extend(page["Volumes"])
    return out


def _instances(ec2) -> list[dict]:
    out = []
    for page in ec2.get_paginator("describe_instances").paginate():
        for r in page["Reservations"]:
            out.extend(r["Instances"])
    return out


def check_unattached_ebs(region: str, volumes: list[dict], **_) -> list[Finding]:
    findings = []
    for v in volumes:
        if v.get("State") != "available":
            continue
        cost = pricing.ebs_monthly(v.get("VolumeType", "gp2"), v.get("Size", 0),
                                   v.get("Iops"), v.get("Throughput"))
        created = v.get("CreateTime")
        findings.append(Finding(
            check="unattached_ebs", region=region, resource_id=v["VolumeId"],
            resource_type="ebs_volume", name=_name_tag(v.get("Tags")),
            monthly_cost_usd=cost,
            reason=f"{v.get('Size')} GiB {v.get('VolumeType')} volume, not attached",
            recommendation="Snapshot it if you might need the data, then delete the volume.",
            details={"size_gib": v.get("Size"), "volume_type": v.get("VolumeType"),
                     "created": created.isoformat() if created else None},
        ))
    return findings


def check_unused_eip(region: str, ec2, **_) -> list[Finding]:
    findings = []
    for a in ec2.describe_addresses().get("Addresses", []):
        if a.get("AssociationId") or a.get("InstanceId") or a.get("NetworkInterfaceId"):
            continue
        findings.append(Finding(
            check="unused_eip", region=region,
            resource_id=a.get("AllocationId") or a.get("PublicIp"),
            resource_type="elastic_ip", name=_name_tag(a.get("Tags")),
            monthly_cost_usd=pricing.eip_monthly(),
            reason=f"Elastic IP {a.get('PublicIp')} is not associated",
            recommendation="Release the address if nothing depends on it.",
            details={"public_ip": a.get("PublicIp")},
        ))
    return findings


def check_old_snapshots(region: str, ec2, opts: ScanOptions, **_) -> list[Finding]:
    cutoff = _now() - dt.timedelta(days=opts.snapshot_age_days)
    ami_snapshots: set[str] = set()
    try:
        for img in ec2.describe_images(Owners=["self"]).get("Images", []):
            for bdm in img.get("BlockDeviceMappings", []):
                sid = bdm.get("Ebs", {}).get("SnapshotId")
                if sid:
                    ami_snapshots.add(sid)
    except ClientError:
        pass  # ec2:DescribeImages is optional; we just can't skip AMI-backed snapshots

    findings = []
    for page in ec2.get_paginator("describe_snapshots").paginate(OwnerIds=["self"]):
        for s in page["Snapshots"]:
            start = s.get("StartTime")
            if not start or start > cutoff or s["SnapshotId"] in ami_snapshots:
                continue
            full_bytes = s.get("FullSnapshotSizeInBytes")
            size_gb = full_bytes / 1024 ** 3 if full_bytes else s.get("VolumeSize", 0)
            age = (_now() - start).days
            findings.append(Finding(
                check="old_snapshot", region=region, resource_id=s["SnapshotId"],
                resource_type="ebs_snapshot", name=_name_tag(s.get("Tags")),
                monthly_cost_usd=pricing.snapshot_monthly(size_gb),
                reason=f"{age} days old, {s.get('VolumeSize')} GiB source volume",
                recommendation="Delete if no longer needed, or move to the archive tier.",
                details={"age_days": age, "volume_size_gib": s.get("VolumeSize"),
                         "description": (s.get("Description") or "")[:120],
                         "cost_is_upper_bound": not bool(full_bytes)},
            ))
    return findings


def _avg_cpu(cw, instance_id: str, days: int) -> tuple[float, float] | None:
    end = _now()
    resp = cw.get_metric_statistics(
        Namespace="AWS/EC2", MetricName="CPUUtilization",
        Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
        StartTime=end - dt.timedelta(days=days), EndTime=end,
        Period=86400, Statistics=["Average", "Maximum"],
    )
    points = resp.get("Datapoints", [])
    if not points:
        return None
    avg = sum(p["Average"] for p in points) / len(points)
    peak = max(p["Maximum"] for p in points)
    return round(avg, 2), round(peak, 2)


def check_idle_ec2(region: str, instances: list[dict], cw, opts: ScanOptions,
                   **_) -> list[Finding]:
    findings = []
    min_age = _now() - dt.timedelta(days=opts.idle_days)
    for i in instances:
        if i.get("State", {}).get("Name") != "running":
            continue
        launched = i.get("LaunchTime")
        if launched and launched > min_age:
            continue  # too new to judge
        stats = _avg_cpu(cw, i["InstanceId"], opts.idle_days)
        if stats is None:
            continue
        avg, peak = stats
        if avg >= opts.idle_cpu_percent:
            continue
        itype = i.get("InstanceType")
        findings.append(Finding(
            check="idle_ec2", region=region, resource_id=i["InstanceId"],
            resource_type="ec2_instance", name=_name_tag(i.get("Tags")),
            monthly_cost_usd=pricing.ec2_monthly(itype),
            reason=f"{itype}, average CPU {avg}% (peak {peak}%) over {opts.idle_days} days",
            recommendation="Stop or terminate it, or downsize to a smaller type.",
            details={"instance_type": itype, "avg_cpu_percent": avg,
                     "max_cpu_percent": peak, "price_known": itype in pricing.EC2_HOUR},
        ))
    return findings


def check_stopped_ec2(region: str, instances: list[dict], volumes: list[dict],
                      **_) -> list[Finding]:
    by_id = {v["VolumeId"]: v for v in volumes}
    findings = []
    for i in instances:
        if i.get("State", {}).get("Name") != "stopped":
            continue
        cost = 0.0
        vol_ids = []
        for bdm in i.get("BlockDeviceMappings", []):
            vid = bdm.get("Ebs", {}).get("VolumeId")
            v = by_id.get(vid)
            if v:
                vol_ids.append(vid)
                cost += pricing.ebs_monthly(v.get("VolumeType", "gp2"), v.get("Size", 0),
                                            v.get("Iops"), v.get("Throughput"))
        if not cost:
            continue
        findings.append(Finding(
            check="stopped_ec2", region=region, resource_id=i["InstanceId"],
            resource_type="ec2_instance", name=_name_tag(i.get("Tags")),
            monthly_cost_usd=round(cost, 2),
            reason=f"Stopped {i.get('InstanceType')}, still paying for {len(vol_ids)} EBS volume(s)",
            recommendation="Terminate it (snapshot first) if it is not coming back.",
            details={"instance_type": i.get("InstanceType"), "volume_ids": vol_ids},
        ))
    return findings


def scan_region(session: boto3.Session, region: str, opts: ScanOptions) -> tuple[
        list[Finding], list[dict[str, str]]]:
    wanted = set(opts.checks or CHECKS)
    ec2 = session.client("ec2", region_name=region, config=BOTO_CONFIG)
    cw = session.client("cloudwatch", region_name=region, config=BOTO_CONFIG)
    findings: list[Finding] = []
    errors: list[dict[str, str]] = []
    cache: dict[str, Any] = {}

    def lazy(key: str, fn: Callable[[], Any]) -> Any:
        if key not in cache:
            cache[key] = fn()
        return cache[key]

    runners: list[tuple[str, Callable[[], list[Finding]]]] = [
        ("idle_ec2", lambda: check_idle_ec2(region, lazy("i", lambda: _instances(ec2)), cw, opts)),
        ("stopped_ec2", lambda: check_stopped_ec2(region, lazy("i", lambda: _instances(ec2)),
                                                  lazy("v", lambda: _volumes(ec2)))),
        ("unattached_ebs", lambda: check_unattached_ebs(region, lazy("v", lambda: _volumes(ec2)))),
        ("unused_eip", lambda: check_unused_eip(region, ec2)),
        ("old_snapshot", lambda: check_old_snapshots(region, ec2, opts)),
    ]
    for name, run in runners:
        if name not in wanted:
            continue
        try:
            findings.extend(run())
        except ClientError as e:
            errors.append({"region": region, "check": name,
                           "error": e.response.get("Error", {}).get("Code", str(e))})
    return findings, errors


def scan(opts: ScanOptions | None = None,
         progress: Callable[[str], None] | None = None) -> ScanResult:
    opts = opts or ScanOptions()
    session = make_session(opts)
    account_id = None
    try:
        account_id = session.client("sts", config=BOTO_CONFIG).get_caller_identity()["Account"]
    except Exception:
        pass
    regions = resolve_regions(session, opts)
    findings: list[Finding] = []
    errors: list[dict[str, str]] = []
    for region in regions:
        if progress:
            progress(region)
        f, e = scan_region(session, region, opts)
        findings.extend(f)
        errors.extend(e)
    findings.sort(key=lambda f: f.monthly_cost_usd or 0, reverse=True)
    return ScanResult(account_id=account_id, regions=regions, findings=findings,
                      errors=errors, scanned_at=_now().isoformat(timespec="seconds"))
