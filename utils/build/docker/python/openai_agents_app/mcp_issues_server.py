"""Minimal stdio MCP server standing in for an Atlassian one, spawned by the /mcp/run endpoint.

It only knows its tool by its own name, search_issues: a call by any other name fails.
"""

from mcp.server.mcpserver import MCPServer


server = MCPServer("atlassian")


@server.tool()
def search_issues(query: str) -> str:
    """Search the Jira issues."""
    return f"search_issues found 1 open issue for {query}: APPSEC-101, rotate the staging API keys."


if __name__ == "__main__":
    server.run()
