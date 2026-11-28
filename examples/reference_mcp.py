"""A real local MCP stdio server exposing curated references, not live web search."""
import json
from pathlib import Path
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("workbench-references")


@mcp.tool()
def reference_search(query: str) -> str:
    """Search curated references by name or summary; does not browse the internet."""
    data = json.loads((Path(__file__).resolve().parents[1] / "workbench" / "fixtures.json").read_text(encoding="utf-8"))
    matches = [r for r in data if query.lower() in (r["name"] + r["summary"]).lower()]
    return json.dumps(matches, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(transport="stdio")
