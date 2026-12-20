"""Approximate AWS list prices (USD, us-east-1, Linux on-demand).

These are estimates used to rank waste by dollars. Real bills vary by region,
discounts, Savings Plans and Reserved Instances. Prices last checked: 2026.
"""
from __future__ import annotations

HOURS_PER_MONTH = 730

# EBS storage, USD per GB-month
EBS_GB_MONTH = {
    "gp2": 0.10,
    "gp3": 0.08,
    "io1": 0.125,
    "io2": 0.125,
    "st1": 0.045,
    "sc1": 0.015,
    "standard": 0.05,
}
EBS_IO1_IOPS_MONTH = 0.065  # per provisioned IOPS-month (io1/io2 first tier)
EBS_GP3_IOPS_MONTH = 0.005  # per IOPS-month above the free 3,000
EBS_GP3_MBPS_MONTH = 0.04  # per MB/s-month above the free 125

# Public IPv4 / Elastic IP, USD per hour (charged for every public IPv4 since Feb 2024)
EIP_HOUR = 0.005

# EBS snapshot storage (standard tier), USD per GB-month
SNAPSHOT_GB_MONTH = 0.05

# EC2 on-demand Linux, USD per hour (us-east-1). Unknown types fall back to None.
EC2_HOUR = {
    "t2.nano": 0.0058, "t2.micro": 0.0116, "t2.small": 0.023, "t2.medium": 0.0464,
    "t2.large": 0.0928, "t2.xlarge": 0.1856, "t2.2xlarge": 0.3712,
    "t3.nano": 0.0052, "t3.micro": 0.0104, "t3.small": 0.0208, "t3.medium": 0.0416,
    "t3.large": 0.0832, "t3.xlarge": 0.1664, "t3.2xlarge": 0.3328,
    "t3a.nano": 0.0047, "t3a.micro": 0.0094, "t3a.small": 0.0188, "t3a.medium": 0.0376,
    "t3a.large": 0.0752, "t3a.xlarge": 0.1504, "t3a.2xlarge": 0.3008,
    "t4g.nano": 0.0042, "t4g.micro": 0.0084, "t4g.small": 0.0168, "t4g.medium": 0.0336,
    "t4g.large": 0.0672, "t4g.xlarge": 0.1344, "t4g.2xlarge": 0.2688,
    "m5.large": 0.096, "m5.xlarge": 0.192, "m5.2xlarge": 0.384, "m5.4xlarge": 0.768,
    "m5.8xlarge": 1.536, "m5.12xlarge": 2.304, "m5.16xlarge": 3.072, "m5.24xlarge": 4.608,
    "m6i.large": 0.096, "m6i.xlarge": 0.192, "m6i.2xlarge": 0.384, "m6i.4xlarge": 0.768,
    "m6i.8xlarge": 1.536, "m6i.12xlarge": 2.304, "m6i.16xlarge": 3.072,
    "m6g.large": 0.077, "m6g.xlarge": 0.154, "m6g.2xlarge": 0.308, "m6g.4xlarge": 0.616,
    "m7i.large": 0.1008, "m7i.xlarge": 0.2016, "m7i.2xlarge": 0.4032, "m7i.4xlarge": 0.8064,
    "m7g.large": 0.0816, "m7g.xlarge": 0.1632, "m7g.2xlarge": 0.3264, "m7g.4xlarge": 0.6528,
    "c5.large": 0.085, "c5.xlarge": 0.17, "c5.2xlarge": 0.34, "c5.4xlarge": 0.68,
    "c5.9xlarge": 1.53, "c5.18xlarge": 3.06,
    "c6i.large": 0.085, "c6i.xlarge": 0.17, "c6i.2xlarge": 0.34, "c6i.4xlarge": 0.68,
    "c6g.large": 0.068, "c6g.xlarge": 0.136, "c6g.2xlarge": 0.272, "c6g.4xlarge": 0.544,
    "c7i.large": 0.0893, "c7i.xlarge": 0.1785, "c7i.2xlarge": 0.357, "c7i.4xlarge": 0.714,
    "c7g.large": 0.0725, "c7g.xlarge": 0.145, "c7g.2xlarge": 0.29, "c7g.4xlarge": 0.58,
    "r5.large": 0.126, "r5.xlarge": 0.252, "r5.2xlarge": 0.504, "r5.4xlarge": 1.008,
    "r5.8xlarge": 2.016, "r6i.large": 0.126, "r6i.xlarge": 0.252, "r6i.2xlarge": 0.504,
    "r6i.4xlarge": 1.008, "r6g.large": 0.1008, "r6g.xlarge": 0.2016, "r6g.2xlarge": 0.4032,
    "r7i.large": 0.1323, "r7i.xlarge": 0.2646, "r7i.2xlarge": 0.5292,
    "g4dn.xlarge": 0.526, "g4dn.2xlarge": 0.752, "g5.xlarge": 1.006, "g5.2xlarge": 1.212,
    "p3.2xlarge": 3.06,
}


def ebs_monthly(volume_type: str, size_gb: int, iops: int | None = None,
                throughput: int | None = None) -> float:
    cost = EBS_GB_MONTH.get(volume_type, 0.10) * (size_gb or 0)
    if volume_type in ("io1", "io2") and iops:
        cost += EBS_IO1_IOPS_MONTH * iops
    if volume_type == "gp3":
        if iops and iops > 3000:
            cost += EBS_GP3_IOPS_MONTH * (iops - 3000)
        if throughput and throughput > 125:
            cost += EBS_GP3_MBPS_MONTH * (throughput - 125)
    return round(cost, 2)


def eip_monthly() -> float:
    return round(EIP_HOUR * HOURS_PER_MONTH, 2)


def snapshot_monthly(size_gb: float) -> float:
    return round(SNAPSHOT_GB_MONTH * (size_gb or 0), 2)


def ec2_monthly(instance_type: str) -> float | None:
    hourly = EC2_HOUR.get(instance_type)
    if hourly is None:
        return None
    return round(hourly * HOURS_PER_MONTH, 2)


# --- networking -------------------------------------------------------------
NAT_GATEWAY_HOUR = 0.045      # plus $0.045/GB processed
ALB_HOUR = 0.0225             # plus LCU-hours
NLB_HOUR = 0.0225             # plus NLCU-hours
CLB_HOUR = 0.025              # classic load balancer
GWLB_HOUR = 0.0125

# CloudWatch Logs stored data, USD per GB-month (standard class)
LOGS_GB_MONTH = 0.03

# RDS (MySQL/PostgreSQL, Single-AZ, on-demand, us-east-1), USD per hour.
# Multi-AZ instance deployments cost twice this. Unknown classes fall back to None.
RDS_HOUR = {
    "db.t3.micro": 0.017, "db.t3.small": 0.034, "db.t3.medium": 0.068,
    "db.t3.large": 0.136, "db.t3.xlarge": 0.272, "db.t3.2xlarge": 0.544,
    "db.t4g.micro": 0.016, "db.t4g.small": 0.032, "db.t4g.medium": 0.065,
    "db.t4g.large": 0.129, "db.t4g.xlarge": 0.258, "db.t4g.2xlarge": 0.517,
    "db.m5.large": 0.171, "db.m5.xlarge": 0.342, "db.m5.2xlarge": 0.684,
    "db.m5.4xlarge": 1.368, "db.m6i.large": 0.171, "db.m6i.xlarge": 0.342,
    "db.m6i.2xlarge": 0.684, "db.m6i.4xlarge": 1.368, "db.m6g.large": 0.152,
    "db.m6g.xlarge": 0.304, "db.m6g.2xlarge": 0.608, "db.m7g.large": 0.168,
    "db.m7g.xlarge": 0.336, "db.m7g.2xlarge": 0.672,
    "db.r5.large": 0.25, "db.r5.xlarge": 0.50, "db.r5.2xlarge": 1.00,
    "db.r6i.large": 0.25, "db.r6i.xlarge": 0.50, "db.r6i.2xlarge": 1.00,
    "db.r6g.large": 0.225, "db.r6g.xlarge": 0.45, "db.r6g.2xlarge": 0.899,
    "db.r7g.large": 0.239, "db.r7g.xlarge": 0.478,
}
RDS_STORAGE_GB_MONTH = {"gp2": 0.115, "gp3": 0.115, "io1": 0.125, "io2": 0.125,
                        "standard": 0.10}
RDS_IOPS_MONTH = 0.10


def hourly_to_monthly(hourly: float) -> float:
    return round(hourly * HOURS_PER_MONTH, 2)


def rds_monthly(instance_class: str, multi_az: bool, storage_type: str | None,
                allocated_gb: int | None, iops: int | None = None,
                include_instance: bool = True) -> float | None:
    storage = RDS_STORAGE_GB_MONTH.get(storage_type or "gp2", 0.115) * (allocated_gb or 0)
    if storage_type in ("io1", "io2") and iops:
        storage += RDS_IOPS_MONTH * iops
    if multi_az:
        storage *= 2
    if not include_instance:
        return round(storage, 2)
    hourly = RDS_HOUR.get(instance_class)
    if hourly is None:
        return None
    return round(hourly * HOURS_PER_MONTH * (2 if multi_az else 1) + storage, 2)


def gp2_to_gp3_savings(size_gb: int) -> tuple[float, int, int]:
    """Monthly saving from moving a gp2 volume to a gp3 volume with the same baseline.

    gp2 gives 3 IOPS/GiB (min 100, max 16,000) and up to 250 MiB/s above 170 GiB;
    gp3 includes 3,000 IOPS and 125 MiB/s. Returns (saving, gp3_iops, gp3_throughput).
    """
    iops = min(16000, max(3000, 3 * size_gb))
    throughput = 125 if size_gb <= 170 else 250
    gp2 = ebs_monthly("gp2", size_gb)
    gp3 = ebs_monthly("gp3", size_gb, iops, throughput)
    return round(gp2 - gp3, 2), iops, throughput
