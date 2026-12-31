import os
from typing import Any

from agents import Agent, ModelSettings, Runner, set_default_openai_client, set_tracing_disabled
from agents.items import ToolCallItem, ToolCallOutputItem
from agents.mcp import MCPServerStdio
from fastapi import FastAPI
from openai import AsyncOpenAI
from pydantic import BaseModel

app = FastAPI(
    title="openai-agents framework library test server",
    description="""
The reference implementation of the openai-agents framework library test server.

Implement the API specified below to enable your framework to run all of the shared tests.
""",
)

# Keep the SDK from exporting its own traces to OpenAI.
set_tracing_disabled(True)
# The SDK adds a per-run prompt_cache_key to the requests sent to api.openai.com only: through the test agent, the
# request bodies stay the same from run to run, and match their cassettes.
set_default_openai_client(AsyncOpenAI(base_url=f"{os.getenv('DD_TRACE_AGENT_URL')}/vcr/openai"), use_for_tracing=False)

# The server name prefixes the names of its tools when the agent includes server names in tool names.
MCP_ISSUES_SERVER_NAME = "atlassian"
MCP_ISSUES_SERVER = {"command": "python", "args": ["-m", "integration_frameworks.mcp_issues_server"]}


class McpRunRequest(BaseModel):
    model: str
    input: str
    include_server_in_tool_names: bool = False


@app.post("/mcp/run")
async def mcp_run(request: McpRunRequest) -> dict[str, Any]:
    """Runner.run with an agent whose tools come from a stdio MCP server; returns the tool calls the run made."""
    async with MCPServerStdio(name=MCP_ISSUES_SERVER_NAME, params=MCP_ISSUES_SERVER) as server:
        agent = Agent(
            name="triage",
            model=request.model,
            model_settings=ModelSettings(temperature=0),
            mcp_servers=[server],
            mcp_config={"include_server_in_tool_names": request.include_server_in_tool_names},
        )
        result = await Runner.run(agent, request.input)

    return {
        "final_output": result.final_output,
        "tool_calls": [
            {"call_id": item.raw_item.call_id, "name": item.raw_item.name, "arguments": item.raw_item.arguments}
            for item in result.new_items
            if isinstance(item, ToolCallItem)
        ],
        "tool_outputs": [
            {"call_id": item.raw_item["call_id"], "output": item.output}
            for item in result.new_items
            if isinstance(item, ToolCallOutputItem)
        ],
    }
