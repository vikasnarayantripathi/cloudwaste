"""Cloud Waste Detector: find and rank AWS waste by dollars, read-only."""
__version__ = "0.1.0"

from .scanner import CHECKS, Finding, ScanOptions, ScanResult, scan  # noqa: E402,F401
