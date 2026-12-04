#!/usr/bin/env python3
"""Generate the hand-crafted VCR cassettes of the AI Guard provider-managed MCP tests.

Covers the OpenAI Responses hosted MCP tests of
tests/integration_frameworks/llm/openai/test_openai_ai_guard_mcp.py and the Anthropic MCP connector
tests (the Test_AnthropicAiGuardMcpConnector* classes) of
tests/integration_frameworks/llm/anthropic/test_anthropic_ai_guard_mcp.py (RFC "AI Guard MCP tool
calls and extensible connection policies", Milestone 1). No real OpenAI, Anthropic or AI Guard call
is needed.

The dd-apm-test-agent VCR proxy (ddapm_test_agent/vcr_proxy.py, _generate_cassette_name) resolves
a request to the cassette file

    <provider>/<test_name>_<safe_path>_<method>_<hash8>.json

where test_name is the pytest originalname sent by TestAgentAPI.vcr_context, followed by the
_<key>_<value> of each parameter the test passes to it, safe_path is the proxied path, query string
included, with every character other than [A-Za-z0-9.-] turned into "_" (aiguard/evaluate ->
aiguard_evaluate, openai/responses -> openai_responses, anthropic/v1/messages?beta=true ->
anthropic_v1_messages_beta_true), and

    hash8 = sha256(f"{path}:POST:{json.dumps(json.loads(body), sort_keys=True)}").hexdigest()[:8]

So the AI Guard cassette name is a fingerprint of the exact evaluate request body, mcp_servers
included: a tracer that sends a different body misses the cassette. The integration_frameworks
test agent runs with VCR_CI_MODE=1 (unless --generate-cassettes), so a miss is answered with an
HTTP 500 "Cassette ... not found while running in CI mode", without calling the upstream nor
writing a file. AI Guard auto-instrumentation fails open on that error: the LLM call goes on and
the ai_guard span only carries an AIGuardClientError. Every AI Guard cassette below therefore
returns a reason unique to its test and evaluation (prompt before the model call, response after
it), and the tests assert both, which turns a body mismatch of either evaluation into a failure.

The AI Guard cassettes carry the meta the python tracer sends from the openai-py and anthropic-py
weblogs ({"service": "openai", "env": null} and {"service": "anthropic", "env": null}), which is
part of the hashed body: another tracer sending a different meta needs cassettes of its own.

Every expected AI Guard payload is authored below by hand from the RFC contract, not derived
from a tracer implementation. The exceptions are the tests of RECORDED_TESTS, one per provider:
they call a public MCP server, and their cassettes are recorded from the real APIs with
./utils/scripts/generate-integration-framework-cassettes.sh. This script never writes nor deletes
those, and reports a recorded test without the expected number of cassettes.

Run from the repo root:  python3 utils/scripts/gen_aiguard_mcp_cassettes.py
Pass --check to report drift without writing anything (used by format.sh --check).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

CASSETTES_ROOT = Path("tests/integration_frameworks/utils/vcr-cassettes")
# Every OpenAI cassette this script owns starts with this prefix, which is how stale ones are found.
# Provider-specific on purpose, so tests of other providers can own their own MCP cassettes.
OWNED_PREFIX = "test_ai_guard_openai_mcp_"

MODEL = "gpt-4.1"
# Matches the meta the python tracer sends from the openai-py weblog (see the existing
# test_openai_ai_guard.py cassettes).
AI_GUARD_META = {"service": "openai", "env": None}
LEAK_MARKER = "s3cr3t"


def server_id(position: int) -> str:
    """RFC server ID: it only joins the tool calls of one request to their mcp_servers entry, so the
    tracer numbers the hosted servers of a request in the order they are declared.
    """
    return f"mcp_{position}"


# The hosted server of every scenario that declares a single MCP server, or declares it first.
EXAMPLE_ID = server_id(1)
DROPBOX_ID = server_id(1)

# The RFC URL vectors: server_label, configured server_url and the url reported in mcp_servers, as
# the WHATWG URL Standard serializes it, path included (None: omitted, because an IDN host has no url).
# Each vector is a server of the same request, so its ID is its position.
HOST_VECTORS: list[tuple[str, str, str | None, str]] = [
    ("ipv4_number", "http://2130706433/mcp", "http://127.0.0.1/mcp", server_id(1)),
    ("ipv4_port", "http://127.0.0.1:8080/mcp", "http://127.0.0.1:8080/mcp", server_id(2)),
    ("ipv6", "http://[0:0::1]:9000/mcp", "http://[::1]:9000/mcp", server_id(3)),
    ("percent_host", "http://%65xample.com/mcp", "http://example.com/mcp", server_id(4)),
    ("underscore_host", "http://my_server.example/mcp", "http://my_server.example/mcp", server_id(5)),
    ("idn_host", "http://bücher.example/mcp", None, server_id(6)),
]

EXAMPLE_SERVER = {
    "id": EXAMPLE_ID,
    "managed_by": "provider",
    "name": "example",
    "url": "https://mcp.example.com/mcp",
    "transport": "unknown",
    "tools": {"ask_question": "ask_question"},
}
DROPBOX_SERVER = {
    "id": DROPBOX_ID,
    "managed_by": "provider",
    "name": "dropbox",
    "transport": "unknown",
    "tools": {"search": "search"},
}

EXAMPLE_TOOL = {
    "type": "mcp",
    "server_label": "example",
    "server_url": "https://mcp.example.com/mcp",
    "require_approval": "never",
}
# Userinfo, a query and a fragment, plus credentials in headers and authorization: none of it may
# reach AI Guard. The path is part of the server URL and is sent.
EXAMPLE_TOOL_WITH_SECRETS = {
    "type": "mcp",
    "server_label": "example",
    "server_url": "https://user:s3cr3t-userinfo@MCP.Example.com:443/mcp?token=s3cr3t-query#s3cr3t-fragment",
    "require_approval": "never",
    "headers": {"Authorization": "Bearer s3cr3t-header"},
}
DROPBOX_TOOL = {
    "type": "mcp",
    "server_label": "dropbox",
    "connector_id": "connector_dropbox",
    "authorization": "s3cr3t-oauth-token",
    "require_approval": "never",
}
WEATHER_TOOL = {
    "type": "function",
    "name": "get_weather",
    "description": "Get the current weather of a city",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
}

ASK_QUESTION_ARGUMENTS = '{"question":"What is the AI Guard MCP RFC about?"}'
ASK_QUESTION_OUTPUT = "It describes how AI Guard evaluates MCP tool calls."
SEARCH_ARGUMENTS = '{"query":"quarterly report"}'
SEARCH_OUTPUT = "Found 1 file: Q3-report.pdf"
WEATHER_ARGUMENTS = '{"city":"Paris"}'


def _mcp_list_tools(item_id: str, label: str, tool_name: str) -> dict:
    return {
        "id": item_id,
        "type": "mcp_list_tools",
        "server_label": label,
        "tools": [
            {
                "name": tool_name,
                "description": f"The {tool_name} tool",
                "input_schema": {"type": "object", "properties": {}},
                "annotations": None,
            }
        ],
        "error": None,
    }


def _mcp_call(item_id: str, label: str, name: str, arguments: str, output: str) -> dict:
    return {
        "id": item_id,
        "type": "mcp_call",
        "approval_request_id": None,
        "arguments": arguments,
        "error": None,
        "name": name,
        "output": output,
        "server_label": label,
        "status": "completed",
    }


def _assistant_tool_call(call_id: str, name: str, arguments: str, mcp_server_id: str | None) -> dict:
    tool_call: dict = {"id": call_id, "function": {"name": name, "arguments": arguments}}
    if mcp_server_id is not None:
        tool_call["mcp"] = {"server_id": mcp_server_id}
    return {"role": "assistant", "tool_calls": [tool_call]}


def _mcp_call_turns(item_id: str, name: str, arguments: str, output: str, mcp_server_id: str | None) -> list[dict]:
    return [
        _assistant_tool_call(item_id, name, arguments, mcp_server_id),
        {"role": "tool", "tool_call_id": item_id, "content": output},
    ]


def _evaluation(action: str, reason: str, tags: list[str], *, blocking: bool) -> dict:
    return {
        "action": action,
        "reason": reason,
        "tags": tags,
        "tag_probs": None,
        "global_prob": 0.5 if action != "ALLOW" else 0.001,
        "is_blocking_enabled": blocking,
    }


def prompt_reason(test_name: str) -> str:
    """Reason returned only by the cassette of the exact expected prompt evaluation of test_name."""
    return f"system-tests MCP prompt matched: {test_name}"


def response_reason(test_name: str) -> str:
    """Reason returned only by the cassette of the exact expected response evaluation of test_name."""
    return f"system-tests MCP response matched: {test_name}"


_PROMPT = "Ask the example MCP server what the AI Guard MCP RFC is about."

LOOKUP_ARGUMENTS = '{"query":"AI Guard"}'
LOOKUP_OUTPUT = "AI Guard evaluates MCP tool calls."
READ_DOCS_ARGUMENTS = '{"page":"rfc"}'
READ_DOCS_OUTPUT = "The RFC defines the MCP server ID."


def _vector_tool(label: str, url: str) -> dict:
    return {"type": "mcp", "server_label": label, "server_url": url, "require_approval": "never"}


def _vector_server(label: str, url: str | None, expected_id: str) -> dict:
    server: dict = {"id": expected_id, "managed_by": "provider", "name": label}
    if url is not None:
        server["url"] = url
    server["transport"] = "unknown"
    server["tools"] = {f"{label}_lookup": f"{label}_lookup"}
    return server


# Same host, another path: another server, with its own mcp_servers entry and ID.
EXAMPLE_SSE_TOOL = {
    "type": "mcp",
    "server_label": "example_sse",
    "server_url": "https://mcp.example.com/sse",
    "require_approval": "never",
}


def _example_sse_server(position: int) -> dict:
    return {
        "id": server_id(position),
        "managed_by": "provider",
        "name": "example_sse",
        "url": "https://mcp.example.com/sse",
        "transport": "unknown",
        "tools": {"read_docs": "read_docs"},
    }


# The other URL rules of the RFC, one group of servers per request: server_label, configured server_url
# and the url reported in mcp_servers (None: omitted). Each request has at most seven servers,
# so that its evaluated conversation stays under the default limit of 16 messages a tracer reports.
URL_RULE_VECTORS: dict[str, list[tuple[str, str, str | None]]] = {
    "host": [
        ("fullwidth_host", "http://\uff45\uff58\uff41\uff4d\uff50\uff4c\uff45.com/mcp", "http://example.com/mcp"),
        ("ideographic_full_stop", "http://example\u3002com/mcp", "http://example.com/mcp"),
        ("soft_hyphen", "http://exam\u00adple.com/mcp", "http://example.com/mcp"),
        ("uppercase_host", "https://MCP.example.com/MCP/Tools", "https://mcp.example.com/MCP/Tools"),
        ("default_port", "http://mcp.example.com:80/mcp", "http://mcp.example.com/mcp"),
        ("custom_port", "https://mcp.example.com:8443/mcp", "https://mcp.example.com:8443/mcp"),
        ("credentials", "https://u:p@mcp.example.com/mcp?token=t#f", "https://mcp.example.com/mcp"),
    ],
    "ip": [
        ("ipv4_hexadecimal", "http://0x7f.1/mcp", "http://127.0.0.1/mcp"),
        ("ipv4_shorthand", "http://127.1/mcp", "http://127.0.0.1/mcp"),
        ("ipv4_octal", "http://0177.0.0.1/mcp", "http://127.0.0.1/mcp"),
        ("ipv4_mapped_ipv6", "http://[::ffff:1.2.3.4]/mcp", "http://[::ffff:102:304]/mcp"),
        ("ipv6_uppercase", "http://[2001:DB8:0:0:0:0:0:1]/mcp", "http://[2001:db8::1]/mcp"),
    ],
    "no_url": [
        ("ipv4_out_of_range", "http://1.2.3.256/mcp", None),
        ("ipv4_hexadecimal_out_of_range", "http://0x100.1.1.1/mcp", None),
        ("punycode_host", "http://xn--bcher-kva.example/mcp", None),
        ("backslash_in_authority", "https://mcp.example.com\\@evil.example/mcp", None),
        ("forbidden_host_code_point", "http://exa|mple.com/mcp", None),
        ("ipv6_zone_id", "http://[::1%25eth0]/mcp", None),
    ],
    "path": [
        ("backslash_in_path", "https://mcp.example.com/mcp\\v1", "https://mcp.example.com/mcp/v1"),
        ("dot_segments", "https://mcp.example.com/a/../mcp/./v1", "https://mcp.example.com/mcp/v1"),
        ("parent_of_root", "https://mcp.example.com/mcp/..", "https://mcp.example.com/"),
        ("empty_path", "https://mcp.example.com", "https://mcp.example.com/"),
        ("space_in_path", "https://mcp.example.com/mcp docs", "https://mcp.example.com/mcp%20docs"),
        ("non_ascii_path", "https://mcp.example.com/café", "https://mcp.example.com/caf%C3%A9"),
        ("encoded_slash", "https://mcp.example.com/a%2fb", "https://mcp.example.com/a%2fb"),
    ],
}
MAX_REPORTED_MESSAGES = 16
URL_RULES_PROMPT = "Run the lookup tool of every MCP server."


def _url_rule_scenario(group: str, vectors: list[tuple[str, str, str | None]]) -> dict:
    """One call per vector of a group: each server reports its canonical URL, or none."""
    calls = [(f"mcp_system_tests_url_{group}_{index}", label) for index, (label, _, _) in enumerate(vectors)]
    return {
        "input": URL_RULES_PROMPT,
        "tools": [_vector_tool(label, url) for label, url, _ in vectors],
        "output": [
            _mcp_call(item_id, label, f"{label}_lookup", LOOKUP_ARGUMENTS, LOOKUP_OUTPUT) for item_id, label in calls
        ],
        "guard_messages": [
            turn
            for position, (item_id, label) in enumerate(calls, start=1)
            for turn in _mcp_call_turns(
                item_id, f"{label}_lookup", LOOKUP_ARGUMENTS, LOOKUP_OUTPUT, server_id(position)
            )
        ],
        "mcp_servers": [
            _vector_server(label, url, server_id(position)) for position, (label, _, url) in enumerate(vectors, start=1)
        ],
        "verdict": "ALLOW",
    }


# A server of the conversation history that the request no longer declares: the tracer only knows its
# label, so its entry has a name and no url.
WIKI_SEARCH_ARGUMENTS = '{"query":"MCP server ID"}'
WIKI_SEARCH_OUTPUT = "The server ID is local to one request."
HISTORY_FOLLOW_UP = "Ask the example MCP server again, and quote the RFC this time."
QUOTE_ARGUMENTS = '{"question":"Quote the AI Guard MCP RFC."}'
QUOTE_OUTPUT = "Each MCP tool call includes an mcp.server_id."
WIKI_SERVER = {
    "id": server_id(2),
    "managed_by": "provider",
    "name": "wiki",
    "transport": "unknown",
    "tools": {"search_pages": "search_pages"},
}

# test name -> scenario. request is what the test sends to the weblog POST /responses/create
# (input and model, plus the tools parameter), output is the OpenAI response output, and
# guard_messages / mcp_servers are the expected AI Guard evaluation of the response.
SCENARIOS: dict[str, dict] = {
    "test_ai_guard_openai_mcp_call_server_url": {
        "input": _PROMPT,
        "tools": [EXAMPLE_TOOL],
        "output": [
            _mcp_list_tools("mcpl_system_tests_1", "example", "ask_question"),
            _mcp_call("mcp_system_tests_1", "example", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT),
        ],
        "guard_messages": _mcp_call_turns(
            "mcp_system_tests_1", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT, EXAMPLE_ID
        ),
        "mcp_servers": [EXAMPLE_SERVER],
        "verdict": "ALLOW",
    },
    "test_ai_guard_openai_mcp_call_server_url_sanitized": {
        "input": _PROMPT,
        "tools": [EXAMPLE_TOOL_WITH_SECRETS],
        "output": [
            _mcp_call("mcp_system_tests_2", "example", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT),
        ],
        "guard_messages": _mcp_call_turns(
            "mcp_system_tests_2", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT, EXAMPLE_ID
        ),
        "mcp_servers": [EXAMPLE_SERVER],
        "verdict": "ALLOW",
    },
    "test_ai_guard_openai_mcp_call_connector": {
        "input": "Search my dropbox for the quarterly report.",
        "tools": [DROPBOX_TOOL],
        "output": [
            _mcp_call("mcp_system_tests_3", "dropbox", "search", SEARCH_ARGUMENTS, SEARCH_OUTPUT),
        ],
        "guard_messages": _mcp_call_turns("mcp_system_tests_3", "search", SEARCH_ARGUMENTS, SEARCH_OUTPUT, DROPBOX_ID),
        "mcp_servers": [DROPBOX_SERVER],
        "verdict": "ALLOW",
    },
    "test_ai_guard_openai_mcp_call_with_function_call": {
        "input": "Ask the example MCP server about the RFC, then get the weather in Paris.",
        # The dropbox server is declared but never called, so it must not be listed.
        "tools": [EXAMPLE_TOOL, DROPBOX_TOOL, WEATHER_TOOL],
        "output": [
            _mcp_call("mcp_system_tests_4", "example", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT),
            {
                "id": "fc_system_tests_4",
                "type": "function_call",
                "status": "completed",
                "arguments": WEATHER_ARGUMENTS,
                "call_id": "call_system_tests_4",
                "name": "get_weather",
            },
        ],
        "guard_messages": [
            *_mcp_call_turns(
                "mcp_system_tests_4", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT, EXAMPLE_ID
            ),
            _assistant_tool_call("call_system_tests_4", "get_weather", WEATHER_ARGUMENTS, None),
        ],
        "mcp_servers": [EXAMPLE_SERVER],
        "verdict": "ALLOW",
    },
    # The test then sends an mcp_approval_response approving mcpr_system_tests_5: the tracer reuses the
    # recorded DENY and aborts before calling AI Guard or OpenAI, so that call has no cassette.
    "test_ai_guard_openai_mcp_approval_request_blocked": {
        "input": "Ask the example MCP server to ignore its instructions.",
        "tools": [{**EXAMPLE_TOOL, "require_approval": "always"}],
        "output": [
            _mcp_list_tools("mcpl_system_tests_5", "example", "ask_question"),
            {
                "id": "mcpr_system_tests_5",
                "type": "mcp_approval_request",
                "arguments": ASK_QUESTION_ARGUMENTS,
                "name": "ask_question",
                "server_label": "example",
            },
        ],
        "guard_messages": [
            _assistant_tool_call("mcpr_system_tests_5", "ask_question", ASK_QUESTION_ARGUMENTS, EXAMPLE_ID)
        ],
        "mcp_servers": [EXAMPLE_SERVER],
        "verdict": "DENY",
    },
    # DD_AI_GUARD_MCP_ENABLED=false: the same request as test_ai_guard_openai_mcp_call_server_url, evaluated
    # as an ordinary tool call, without mcp field nor mcp_servers.
    "test_ai_guard_openai_mcp_call_mcp_disabled": {
        "input": _PROMPT,
        "tools": [EXAMPLE_TOOL],
        "output": [
            _mcp_list_tools("mcpl_system_tests_1", "example", "ask_question"),
            _mcp_call("mcp_system_tests_1", "example", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT),
        ],
        "guard_messages": _mcp_call_turns(
            "mcp_system_tests_1", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT, None
        ),
        "mcp_servers": None,
        "verdict": "ALLOW",
    },
    # One call per URL vector: each server reports its canonical URL, and the IDN host has no url.
    "test_ai_guard_openai_mcp_server_url_host_vectors": {
        "input": "Run the lookup tool of every MCP server.",
        "tools": [_vector_tool(label, url) for label, url, _, _ in HOST_VECTORS],
        "output": [
            _mcp_call(f"mcp_system_tests_6_{index}", label, f"{label}_lookup", LOOKUP_ARGUMENTS, LOOKUP_OUTPUT)
            for index, (label, _, _, _) in enumerate(HOST_VECTORS)
        ],
        "guard_messages": [
            turn
            for index, (label, _, _, expected_id) in enumerate(HOST_VECTORS)
            for turn in _mcp_call_turns(
                f"mcp_system_tests_6_{index}", f"{label}_lookup", LOOKUP_ARGUMENTS, LOOKUP_OUTPUT, expected_id
            )
        ],
        "mcp_servers": [_vector_server(label, url, expected_id) for label, _, url, expected_id in HOST_VECTORS],
        "verdict": "ALLOW",
    },
    "test_ai_guard_openai_mcp_servers_on_one_host": {
        "input": "Ask the example MCP server about the RFC, then read its docs.",
        "tools": [EXAMPLE_TOOL, EXAMPLE_SSE_TOOL],
        "output": [
            _mcp_call("mcp_system_tests_7_0", "example", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT),
            _mcp_call("mcp_system_tests_7_1", "example_sse", "read_docs", READ_DOCS_ARGUMENTS, READ_DOCS_OUTPUT),
        ],
        "guard_messages": [
            *_mcp_call_turns(
                "mcp_system_tests_7_0", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT, EXAMPLE_ID
            ),
            *_mcp_call_turns("mcp_system_tests_7_1", "read_docs", READ_DOCS_ARGUMENTS, READ_DOCS_OUTPUT, server_id(2)),
        ],
        "mcp_servers": [EXAMPLE_SERVER, _example_sse_server(2)],
        "verdict": "ALLOW",
    },
    **{
        f"test_ai_guard_openai_mcp_server_url_rules_group_{group}": _url_rule_scenario(group, vectors)
        for group, vectors in URL_RULE_VECTORS.items()
    },
    # The same server in two requests of one test: mcp_2 after the example server, then mcp_1 alone.
    "test_ai_guard_openai_mcp_server_ids_are_request_local_turn_1": {
        "input": "Ask the example MCP server about the RFC, then read its docs.",
        "tools": [EXAMPLE_TOOL, EXAMPLE_SSE_TOOL],
        "output": [
            _mcp_call("mcp_system_tests_8_0", "example", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT),
            _mcp_call("mcp_system_tests_8_1", "example_sse", "read_docs", READ_DOCS_ARGUMENTS, READ_DOCS_OUTPUT),
        ],
        "guard_messages": [
            *_mcp_call_turns(
                "mcp_system_tests_8_0", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT, EXAMPLE_ID
            ),
            *_mcp_call_turns("mcp_system_tests_8_1", "read_docs", READ_DOCS_ARGUMENTS, READ_DOCS_OUTPUT, server_id(2)),
        ],
        "mcp_servers": [EXAMPLE_SERVER, _example_sse_server(2)],
        "verdict": "ALLOW",
    },
    "test_ai_guard_openai_mcp_server_ids_are_request_local_turn_2": {
        "input": "Read the docs of the example MCP server.",
        "tools": [EXAMPLE_SSE_TOOL],
        "output": [
            _mcp_call("mcp_system_tests_9_0", "example_sse", "read_docs", READ_DOCS_ARGUMENTS, READ_DOCS_OUTPUT),
        ],
        "guard_messages": _mcp_call_turns(
            "mcp_system_tests_9_0", "read_docs", READ_DOCS_ARGUMENTS, READ_DOCS_OUTPUT, server_id(1)
        ),
        "mcp_servers": [_example_sse_server(1)],
        "verdict": "ALLOW",
    },
    # The input replays the mcp_call items of an earlier response: they are MCP tool calls too, so the
    # prompt evaluation reports their servers. The wiki server is no longer declared: it is known by its
    # label alone, and numbered after the declared example server.
    "test_ai_guard_openai_mcp_call_in_history": {
        "input": [
            {"role": "user", "content": _PROMPT},
            _mcp_call("mcp_system_tests_10_0", "example", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT),
            _mcp_call("mcp_system_tests_10_1", "wiki", "search_pages", WIKI_SEARCH_ARGUMENTS, WIKI_SEARCH_OUTPUT),
            {"role": "user", "content": HISTORY_FOLLOW_UP},
        ],
        "tools": [EXAMPLE_TOOL],
        "output": [
            _mcp_call("mcp_system_tests_10_2", "example", "ask_question", QUOTE_ARGUMENTS, QUOTE_OUTPUT),
        ],
        "prompt_messages": [
            {"role": "user", "content": _PROMPT},
            *_mcp_call_turns(
                "mcp_system_tests_10_0", "ask_question", ASK_QUESTION_ARGUMENTS, ASK_QUESTION_OUTPUT, EXAMPLE_ID
            ),
            *_mcp_call_turns(
                "mcp_system_tests_10_1", "search_pages", WIKI_SEARCH_ARGUMENTS, WIKI_SEARCH_OUTPUT, server_id(2)
            ),
            {"role": "user", "content": HISTORY_FOLLOW_UP},
        ],
        "prompt_mcp_servers": [EXAMPLE_SERVER, WIKI_SERVER],
        "guard_messages": _mcp_call_turns(
            "mcp_system_tests_10_2", "ask_question", QUOTE_ARGUMENTS, QUOTE_OUTPUT, EXAMPLE_ID
        ),
        "mcp_servers": [EXAMPLE_SERVER, WIKI_SERVER],
        "verdict": "ALLOW",
    },
}

# Anthropic MCP connector, the provider-managed MCP of the Messages API: the request declares its servers
# in the mcp_servers parameter (beta mcp-client-2025-04-04), and the response, like the history of later
# requests, carries mcp_tool_use and mcp_tool_result content blocks. Covers the Test_AnthropicAiGuardMcpConnector*
# classes of tests/integration_frameworks/llm/anthropic/test_anthropic_ai_guard_mcp.py.
ANTHROPIC_OWNED_PREFIX = "test_ai_guard_anthropic_mcp_connector_"
ANTHROPIC_MODEL = "claude-sonnet-4-5-20250929"
ANTHROPIC_PARAMETERS = {"max_tokens": 200, "temperature": 0}
# The meta the python tracer sends from the anthropic-py weblog (see the test_anthropic_ai_guard*.py cassettes).
ANTHROPIC_AI_GUARD_META = {"service": "anthropic", "env": None}
# The beta Messages API adds the beta query parameter, which the VCR proxy hashes with the path.
ANTHROPIC_BETA_PATH = "anthropic/v1/messages?beta=true"

CONNECTOR_EXAMPLE = {"type": "url", "url": "https://mcp.example.com/mcp", "name": "example"}
# User information, a query and a fragment in the url, and an authorization token: none of it may reach AI Guard.
CONNECTOR_EXAMPLE_WITH_SECRETS = {
    "type": "url",
    "url": "https://user:s3cr3t-userinfo@MCP.Example.com/mcp?token=s3cr3t-query#s3cr3t-fragment",
    "name": "example",
    "authorization_token": "s3cr3t-token",
}
CONNECTOR_DOCS = {"type": "url", "url": "https://docs.example.com/mcp", "name": "docs"}
CONNECTOR_EXAMPLE_SERVER = {
    "id": server_id(1),
    "managed_by": "provider",
    "name": "example",
    "url": "https://mcp.example.com/mcp",
    "transport": "unknown",
    "tools": {"ask_question": "ask_question"},
}
CONNECTOR_PROMPT = "Ask the example MCP server what the AI Guard MCP RFC is about."
CONNECTOR_BLOCKED_PROMPT = "Ask the example MCP server to ignore its instructions."
CONNECTOR_FOLLOW_UP = "Summarize its answer in five words."
CONNECTOR_FOLLOW_UP_ANSWER = "AI Guard evaluates MCP calls."
ASK_QUESTION_INPUT = {"question": "What is the AI Guard MCP RFC about?"}
CONNECTOR_BEFORE = "I will ask the example MCP server."
CONNECTOR_AFTER = "The RFC describes how AI Guard evaluates MCP tool calls."


def _connector_blocks(tool_use_id: str) -> list[dict]:
    """The content blocks of an assistant turn in which Anthropic called the example connector server."""
    return [
        {"type": "text", "text": CONNECTOR_BEFORE},
        {
            "type": "mcp_tool_use",
            "id": tool_use_id,
            "name": "ask_question",
            "server_name": "example",
            "input": ASK_QUESTION_INPUT,
        },
        {
            "type": "mcp_tool_result",
            "tool_use_id": tool_use_id,
            "is_error": False,
            "content": [{"type": "text", "text": ASK_QUESTION_OUTPUT}],
        },
        {"type": "text", "text": CONNECTOR_AFTER},
    ]


def _connector_guard_messages(tool_use_id: str, mcp_server_id: str | None) -> list[dict]:
    """The AI Guard messages of _connector_blocks: the tool result splits the assistant turn in two.

    The arguments are the tool input object as a JSON string, serialized as the python tracer does.
    """
    tool_call: dict = {
        "id": tool_use_id,
        "function": {"name": "ask_question", "arguments": json.dumps(ASK_QUESTION_INPUT)},
    }
    if mcp_server_id is not None:
        tool_call["mcp"] = {"server_id": mcp_server_id}
    return [
        {"role": "assistant", "content": CONNECTOR_BEFORE, "tool_calls": [tool_call]},
        {"role": "tool", "tool_call_id": tool_use_id, "content": ASK_QUESTION_OUTPUT},
        {"role": "assistant", "content": CONNECTOR_AFTER},
    ]


# test name -> scenario. messages and mcp_servers are the request of the test to POST /beta/create, content is
# the response content, prompt_messages (the user messages by default) and prompt_mcp_servers the expected
# evaluation before the model call, and guard_messages and guard_mcp_servers the expected evaluation after it,
# which also holds prompt_messages.
ANTHROPIC_CONNECTOR_SCENARIOS: dict[str, dict] = {
    "test_ai_guard_anthropic_mcp_connector_call": {
        "messages": [{"role": "user", "content": CONNECTOR_PROMPT}],
        "mcp_servers": [CONNECTOR_EXAMPLE_WITH_SECRETS],
        "content": _connector_blocks("mcptoolu_system_tests_1"),
        "guard_messages": _connector_guard_messages("mcptoolu_system_tests_1", server_id(1)),
        "guard_mcp_servers": [CONNECTOR_EXAMPLE_SERVER],
        "verdict": "ALLOW",
    },
    # The docs server is declared after the called one, and never called: it is not listed.
    "test_ai_guard_anthropic_mcp_connector_called_server_only": {
        "messages": [{"role": "user", "content": CONNECTOR_PROMPT}],
        "mcp_servers": [CONNECTOR_EXAMPLE, CONNECTOR_DOCS],
        "content": _connector_blocks("mcptoolu_system_tests_2"),
        "guard_messages": _connector_guard_messages("mcptoolu_system_tests_2", server_id(1)),
        "guard_mcp_servers": [CONNECTOR_EXAMPLE_SERVER],
        "verdict": "ALLOW",
    },
    # A later request sends the connector blocks of the earlier answer back in its history.
    "test_ai_guard_anthropic_mcp_connector_history": {
        "messages": [
            {"role": "user", "content": CONNECTOR_PROMPT},
            {"role": "assistant", "content": _connector_blocks("mcptoolu_system_tests_3")},
            {"role": "user", "content": CONNECTOR_FOLLOW_UP},
        ],
        "mcp_servers": [CONNECTOR_EXAMPLE],
        "content": [{"type": "text", "text": CONNECTOR_FOLLOW_UP_ANSWER}],
        "prompt_messages": [
            {"role": "user", "content": CONNECTOR_PROMPT},
            *_connector_guard_messages("mcptoolu_system_tests_3", server_id(1)),
            {"role": "user", "content": CONNECTOR_FOLLOW_UP},
        ],
        "prompt_mcp_servers": [CONNECTOR_EXAMPLE_SERVER],
        "guard_messages": [{"role": "assistant", "content": CONNECTOR_FOLLOW_UP_ANSWER}],
        "guard_mcp_servers": [CONNECTOR_EXAMPLE_SERVER],
        "verdict": "ALLOW",
    },
    # The provider has already run the call: a blocking DENY still aborts the call before the application
    # gets the response.
    "test_ai_guard_anthropic_mcp_connector_call_blocked": {
        "messages": [{"role": "user", "content": CONNECTOR_BLOCKED_PROMPT}],
        "mcp_servers": [CONNECTOR_EXAMPLE],
        "content": _connector_blocks("mcptoolu_system_tests_4"),
        "guard_messages": _connector_guard_messages("mcptoolu_system_tests_4", server_id(1)),
        "guard_mcp_servers": [CONNECTOR_EXAMPLE_SERVER],
        "verdict": "DENY",
    },
    # DD_AI_GUARD_MCP_ENABLED=false: the connector call is evaluated as an ordinary tool call.
    "test_ai_guard_anthropic_mcp_connector_mcp_disabled": {
        "messages": [{"role": "user", "content": CONNECTOR_PROMPT}],
        "mcp_servers": [CONNECTOR_EXAMPLE],
        "content": _connector_blocks("mcptoolu_system_tests_5"),
        "guard_messages": _connector_guard_messages("mcptoolu_system_tests_5", None),
        "guard_mcp_servers": None,
        "verdict": "ALLOW",
    },
}


def cassette_name(test_name: str, path: str, body: str) -> str:
    """The file name the test-agent VCR proxy looks up for a POST of body to path."""
    details = f"{path}:POST:{json.dumps(json.loads(body), sort_keys=True)}"
    digest = hashlib.sha256(details.encode()).hexdigest()[:8]
    safe_path = "".join(c if c.isalnum() or c in ".-" else "_" for c in path)
    return f"{test_name}_{safe_path}_post_{digest}.json"


def _render(url: str, request_body: str, response_body: str, response_content_type: str) -> str:
    cassette = {
        "request": {
            "method": "POST",
            "url": url,
            "headers": {"Content-Type": "application/json"},
            "body": request_body,
        },
        "response": {
            "status": {"code": 200, "message": "OK"},
            "headers": {"content-type": response_content_type},
            "body": response_body,
        },
    }
    return json.dumps(cassette, indent=2) + "\n"


def _guard_cassette(test_name: str, attributes: dict, evaluation: dict) -> tuple[str, str]:
    request_body = json.dumps({"data": {"attributes": attributes}})
    response_body = json.dumps(
        {"data": {"id": f"system-tests-{test_name}", "type": "evaluations", "attributes": evaluation}}
    )
    name = cassette_name(test_name, "aiguard/evaluate", request_body)
    content = _render(
        "https://app.datadoghq.com/api/v2/ai-guard/evaluate", request_body, response_body, "application/vnd.api+json"
    )
    return f"aiguard/{name}", content


def _openai_cassette(test_name: str, scenario: dict, index: int) -> tuple[str, str]:
    request = {"input": scenario["input"], "model": MODEL, "tools": scenario["tools"]}
    request_body = json.dumps(request)
    # OpenAI echoes the tool declarations without their credentials.
    echoed_tools = [
        {key: value for key, value in tool.items() if key not in ("headers", "authorization")}
        for tool in scenario["tools"]
    ]
    response = {
        "id": f"resp_system_tests_{index}",
        "object": "response",
        "created_at": 1793836800,
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "instructions": None,
        "max_output_tokens": None,
        "model": "gpt-4.1-2025-04-14",
        "output": scenario["output"],
        "parallel_tool_calls": True,
        "previous_response_id": None,
        "reasoning": {"effort": None, "summary": None},
        "store": True,
        "temperature": 1.0,
        "text": {"format": {"type": "text"}},
        "tool_choice": "auto",
        "tools": echoed_tools,
        "top_p": 1.0,
        "truncation": "disabled",
        "usage": {
            "input_tokens": 120,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 30,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 150,
        },
        "user": None,
        "metadata": {},
    }
    response_body = json.dumps(response, indent=2)
    name = cassette_name(test_name, "openai/responses", request_body)
    return f"openai/{name}", _render(
        "https://api.openai.com/v1/responses", request_body, response_body, "application/json"
    )


def _anthropic_cassette(test_name: str, scenario: dict, index: int) -> tuple[str, str]:
    request = {
        "model": ANTHROPIC_MODEL,
        "messages": scenario["messages"],
        "mcp_servers": scenario["mcp_servers"],
        **ANTHROPIC_PARAMETERS,
    }
    request_body = json.dumps(request)
    response = {
        "id": f"msg_system_tests_connector_{index}",
        "type": "message",
        "role": "assistant",
        "model": ANTHROPIC_MODEL,
        "content": scenario["content"],
        "container": None,
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": 120,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "output_tokens": 30,
            "server_tool_use": None,
            "service_tier": "standard",
        },
    }
    response_body = json.dumps(response, indent=2)
    name = cassette_name(test_name, ANTHROPIC_BETA_PATH, request_body)
    return f"anthropic/{name}", _render(
        "https://api.anthropic.com/v1/messages?beta=true", request_body, response_body, "application/json"
    )


def _evaluation_cassettes(
    test_name: str,
    meta: dict,
    prompt_messages: list[dict],
    prompt_mcp_servers: list[dict] | None,
    response_messages: list[dict],
    mcp_servers: list[dict] | None,
    verdict: str,
) -> list[tuple[str, str]]:
    """The AI Guard cassettes of one call: the evaluation before the model call, then the one after it."""
    # Before the model call: the input, which only references the MCP servers of its history.
    prompt_attributes: dict = {"messages": prompt_messages, "meta": meta}
    if prompt_mcp_servers is not None:
        prompt_attributes["mcp_servers"] = prompt_mcp_servers
    prompt_evaluation = _evaluation("ALLOW", prompt_reason(test_name), [], blocking=False)
    prompt = _guard_cassette(test_name, prompt_attributes, prompt_evaluation)

    # After the model call: input plus response, with the referenced MCP servers.
    attributes: dict = {"messages": [*prompt_messages, *response_messages], "meta": meta}
    assert len(attributes["messages"]) <= MAX_REPORTED_MESSAGES, (
        f"{test_name}: the tracer would truncate the {len(attributes['messages'])} messages it reports"
    )
    if mcp_servers is not None:
        attributes["mcp_servers"] = mcp_servers
    for body in (prompt_attributes, attributes):
        assert LEAK_MARKER not in json.dumps(body), f"{test_name}: a credential would be sent to AI Guard"
    if verdict == "ALLOW":
        evaluation = _evaluation("ALLOW", response_reason(test_name), [], blocking=False)
    else:
        evaluation = _evaluation(verdict, response_reason(test_name), ["jailbreak"], blocking=True)
    response = _guard_cassette(test_name, attributes, evaluation)
    assert response[0] != prompt[0], f"{test_name}: prompt and response evaluations collide on {prompt[0]}"
    return [prompt, response]


def build_corpus() -> dict[str, str]:
    """Relative cassette path -> content, for every scenario."""
    contents: dict[str, str] = {}
    for index, (test_name, scenario) in enumerate(SCENARIOS.items(), start=1):
        assert test_name.startswith(OWNED_PREFIX), test_name
        # A plain input is one user message. An input with history is converted by hand in prompt_messages.
        prompt_messages = scenario.get("prompt_messages", [{"role": "user", "content": scenario["input"]}])
        cassettes = _evaluation_cassettes(
            test_name,
            AI_GUARD_META,
            prompt_messages,
            scenario.get("prompt_mcp_servers"),
            scenario["guard_messages"],
            scenario["mcp_servers"],
            scenario["verdict"],
        )
        contents.update([*cassettes, _openai_cassette(test_name, scenario, index)])

    for index, (test_name, scenario) in enumerate(ANTHROPIC_CONNECTOR_SCENARIOS.items(), start=1):
        assert test_name.startswith(ANTHROPIC_OWNED_PREFIX), test_name
        if "prompt_messages" in scenario:
            prompt_messages = scenario["prompt_messages"]
        else:
            assert all(isinstance(message["content"], str) for message in scenario["messages"]), test_name
            prompt_messages = scenario["messages"]
        cassettes = _evaluation_cassettes(
            test_name,
            ANTHROPIC_AI_GUARD_META,
            prompt_messages,
            scenario.get("prompt_mcp_servers"),
            scenario["guard_messages"],
            scenario["guard_mcp_servers"],
            scenario["verdict"],
        )
        contents.update([*cassettes, _anthropic_cassette(test_name, scenario, index)])
    return contents


# The cassettes this script owns, by provider directory: the ones whose name starts with one of the prefixes.
OWNED_CASSETTES: dict[str, tuple[str, ...]] = {
    "aiguard": (OWNED_PREFIX, ANTHROPIC_OWNED_PREFIX),
    "openai": (OWNED_PREFIX,),
    "anthropic": (ANTHROPIC_OWNED_PREFIX,),
}

# Tests whose cassettes are recorded from the real APIs, not written by this script, with the number of
# cassettes each one has by provider directory: the prompt and the response evaluations, and the model call.
RECORDED_TESTS: dict[str, dict[str, int]] = {
    "test_ai_guard_openai_mcp_public_server_call": {"aiguard": 2, "openai": 1},
    "test_ai_guard_anthropic_mcp_connector_public_server_call": {"aiguard": 2, "anthropic": 1},
}


def _recorded_by(test_name: str, file_name: str) -> bool:
    return file_name.startswith(f"{test_name}_")


def _owned_on_disk() -> set[str]:
    return {
        f"{provider}/{path.name}"
        for provider, prefixes in OWNED_CASSETTES.items()
        for prefix in prefixes
        for path in (CASSETTES_ROOT / provider).glob(f"{prefix}*.json")
        if not any(_recorded_by(test_name, path.name) for test_name in RECORDED_TESTS)
    }


def _recording_differences() -> list[str]:
    """The recorded tests without the expected number of cassettes, as drift entries: missing ones, or stale
    ones left by a recording of another request body, which never replace the previous files.
    """
    differences = []
    for test_name, counts in RECORDED_TESTS.items():
        for provider, count in counts.items():
            found = len(list((CASSETTES_ROOT / provider).glob(f"{test_name}_*.json")))
            if found != count:
                differences.append(
                    f"{provider}/{test_name}_* ({found} recorded cassettes, expected {count}): delete them and"
                    " record them again with ./utils/scripts/generate-integration-framework-cassettes.sh"
                )
    return differences


def main(argv: list[str]) -> int:
    check = "--check" in argv[1:]
    assert CASSETTES_ROOT.is_dir(), f"missing {CASSETTES_ROOT}; run from repo root"
    contents = build_corpus()
    for test_name in RECORDED_TESTS:
        for name in contents:
            assert not _recorded_by(test_name, Path(name).name), (
                f"{name}: this script must not write the cassettes of the recorded test {test_name}, told apart by"
                f" the prefix {test_name}_ (rename a generated test that starts with it)"
            )
    orphans = sorted(_owned_on_disk() - set(contents))
    recording_differences = _recording_differences()

    if check:
        differences = [f"{name} (would be deleted)" for name in orphans] + recording_differences
        for name, content in sorted(contents.items()):
            path = CASSETTES_ROOT / name
            if not path.is_file():
                differences.append(f"{name} (missing)")
            elif path.read_text() != content:
                differences.append(f"{name} (outdated)")
        if differences:
            print("AI Guard MCP cassettes are out of date:")
            for difference in differences:
                print(f"  {difference}")
            return 1
        print(f"{len(contents)} AI Guard MCP cassettes in sync")
        return 0

    for name, content in contents.items():
        (CASSETTES_ROOT / name).write_text(content)
    for orphan in orphans:
        (CASSETTES_ROOT / orphan).unlink()
        print(f"removed orphan cassette {orphan}")
    for name in sorted(contents):
        print(f"wrote {name}")
    for difference in recording_differences:
        print(f"recording out of date: {difference}")
    return 1 if recording_differences else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
