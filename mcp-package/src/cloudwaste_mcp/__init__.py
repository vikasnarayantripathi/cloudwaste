"""Launcher for the Cloud Waste Detector MCP server (uvx cloud-waste-detector-mcp)."""


def main() -> None:
    from cloudwaste.mcp_server import main as run
    run()
