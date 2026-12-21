"""Tiny stdio MCP server with in-process state, standing in for chrome-devtools-mcp's page ids / snapshot uids."""
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("stateful")
_count = 0


@mcp.tool()
def bump() -> str:
    global _count
    _count += 1
    return str(_count)


if __name__ == "__main__":
    mcp.run()
