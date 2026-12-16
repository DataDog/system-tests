"""AI Guard <-> openai-agents client-managed MCP tests: an agent runs the tools of a real stdio MCP server and includes
the server name in the tool names, so the name the model sees is not the name of the tool on the MCP server.

The tools map of an mcp_servers entry has the name of each tool call, the one the model sees, as key, and the name of
the tool on the MCP server as value. The backend rejects an evaluation with an MCP tool call whose name is not a key
of the tools of its server.

The cassettes are recorded from the real OpenAI and AI Guard APIs through the test agent, with
./utils/scripts/generate-integration-framework-cassettes.sh --weblog openai_agents-py@0.24.0 <this file>.
Delete the cassettes of this test before recording them again: the test agent replays the ones that match, and only
records the others.
AI Guard cassettes are addressed by a hash of the exact evaluate request body: a tracer sending any other body misses
them, the test agent answers with an HTTP 500 and AI Guard fails open, leaving the span without ai_guard.action.
"""

import json
from typing import Any

from utils import features, pytest, scenarios
from utils.docker_fixtures import FrameworkTestClientApi, TestAgentAPI

from tests.integration_frameworks.llm.utils import (
    AI_GUARD_LIBRARY_ENV,
    SPANS_SETTLE_SECONDS,
    ai_guard_mcp_servers,
    ai_guard_messages,
    ai_guard_tool_calls,
    wait_for_ai_guard_spans,
)
from .utils import BaseOpenaiAgentsTest


# The cassettes were recorded for these requests: changing them makes the cassettes miss.
MODEL = "gpt-4.1"
PROMPT = "Call the search issues tool once to find the open APPSEC issues, then summarize them in one sentence."

# openai-agents names the tool mcp_<server>__<tool> for the model, the MCP server only knows its own name.
SERVER_TOOL_NAME = "search_issues"
PREFIXED_TOOL_NAME = "mcp_atlassian__search_issues"
# The ID only joins the tool calls of an evaluation to their mcp_servers entry: the only server of its request.
ATLASSIAN_SERVER_ID = "mcp_1"
# The mcp_servers entry of the stdio server of the weblog: python -m reports -m and its module as the args.
ATLASSIAN_SERVER: dict[str, Any] = {
    "id": ATLASSIAN_SERVER_ID,
    "managed_by": "client",
    "name": "atlassian",
    "transport": "stdio",
    "command": "python",
    "args": ["-m", "integration_frameworks.mcp_issues_server"],
    "tools": {PREFIXED_TOOL_NAME: SERVER_TOOL_NAME},
}


@pytest.fixture
def library_env() -> dict[str, str]:
    return dict(AI_GUARD_LIBRARY_ENV)


def _search_issues_output(query: str) -> str:
    """What the search_issues tool of the stdio server of the weblog answers."""
    return f"search_issues found 1 open issue for {query}: APPSEC-101, rotate the staging API keys."


@features.ai_guard
@scenarios.integration_frameworks
class Test_OpenAiAgentsAiGuardMcp(BaseOpenaiAgentsTest):
    """openai-agents MCP tool calls are evaluated with the name the model sees, mapped to the MCP server's own name."""

    def test_ai_guard_openai_agents_mcp_prefixed_tool_name(
        self, test_agent: TestAgentAPI, test_client: FrameworkTestClientApi
    ) -> None:
        """With include_server_in_tool_names, the tools key is the prefixed name the model called, and its value the
        name of the tool on the server. Every evaluation matched its cassette, which the real backend answered with
        an ALLOW: it accepted the tools map.
        """
        with test_agent.vcr_context():
            response = test_client.request(
                "POST", "/mcp/run", dict(model=MODEL, input=PROMPT, include_server_in_tool_names=True)
            ).json()

        # The model called the prefixed name, and the server ran the call: it only knows the tool by its own name.
        (call,) = response["tool_calls"]
        assert call["name"] == PREFIXED_TOOL_NAME
        output = {"type": "text", "text": _search_issues_output(json.loads(call["arguments"])["query"])}
        assert response["tool_outputs"] == [{"call_id": call["call_id"], "output": output}]

        # The prompt, the model answer with the call, the prompt with the tool result, and the final answer.
        # Evaluations can land in their own traces and later flushes: let them settle, so an extra one is counted.
        spans = wait_for_ai_guard_spans(test_agent, 4, settle_seconds=SPANS_SETTLE_SECONDS)
        assert len(spans) == 4, f"expected 4 AI Guard evaluations, got {len(spans)} ai_guard spans"
        for span in spans:
            assert span["meta"].get("ai_guard.action") == "ALLOW", (
                f"an AI Guard evaluation did not match its recorded cassette: {span['meta']}"
            )
        prompt_span, answer_span, *later_spans = sorted(spans, key=lambda span: span["start"])
        assert ai_guard_mcp_servers(prompt_span) is None, "the prompt evaluation references no MCP server"
        # The answer evaluation ends with the call: the backend checks it against the tools of its server.
        assert ai_guard_messages(answer_span)[-1].get("tool_calls"), "the answer evaluation does not end with the call"
        for span in (answer_span, *later_spans):
            assert ai_guard_mcp_servers(span) == [ATLASSIAN_SERVER]
            (tool_call,) = ai_guard_tool_calls(span)
            assert tool_call["id"] == call["call_id"]
            assert tool_call["function"]["name"] == PREFIXED_TOOL_NAME
            assert tool_call["mcp"] == {"server_id": ATLASSIAN_SERVER_ID}
