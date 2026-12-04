"""Read-only MCP evidence adapter. Default is synthetic; operators may supply a packet."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcp.server.fastmcp import FastMCP
from workbench.incident_data import IncidentPacket, fixture

mcp = FastMCP("payment-incident-evidence")


@mcp.tool()
def read_incident_evidence() -> str:
    """Read normalized monitoring, logs, deployments, provider health and runbook evidence.

    Default data is synthetic. INCIDENT_PACKET_PATH is an operator-owned file path.
    This server never creates tickets or performs remediation.
    """
    path = os.getenv("INCIDENT_PACKET_PATH")
    packet = IncidentPacket.model_validate_json(Path(path).read_text(encoding="utf-8")) if path else fixture()
    return packet.model_dump_json()


if __name__ == "__main__":
    mcp.run(transport="stdio")
