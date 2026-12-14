#!/usr/bin/env python3
"""Keep the AI Guard SDK MCP test scenarios and their VCR cassettes in sync.

What it does, in short: for each scenario of the SDK MCP tests, this script builds the request the
tracer must send to the AI Guard evaluate API. It writes the cassette of that request when the
cassette is written by hand, or checks it when the cassette was recorded from the real API. It
also writes tests/ai_guard/mcp_scenarios.json, the file the tests read their scenarios from.

What is tested. The AI Guard MCP RFC adds two fields to the evaluate request:
- mcp_servers, the list of MCP servers that the request uses
- mcp.server_id, on each tool call that runs on one of those servers
With the SDK, the application builds both fields itself. The tracer sends them unchanged, it does
not send an empty mcp_servers list, and it reports the list it sent in the ai_guard meta struct.
The backend checks that every mcp.server_id points to a server of the list.

Why the scenarios and the cassettes must stay in sync. In the AI_GUARD scenario, the weblog does
not call the real AI Guard API: a VCR container answers with a recorded response. It finds that
response by a hash of the request body. If a scenario changes and its cassette does not, the hash
no longer matches and the test fails. This script prevents that drift.

Two kinds of cassettes:
- Recorded: the scenarios of RECORDED_SCENARIOS. Their cassettes come from the real AI Guard API,
  with ./utils/scripts/generate-ai-guard-cassettes.sh, so they show that the real backend accepts
  these requests. This script never writes them. It only checks that each one still holds the
  request of its scenario, an HTTP 200 and the expected action. When the request of a recorded
  scenario changes, record it again.
- Written by hand: the other scenarios. They need an answer that the real backend does not give
  for their request (a DENY), so this script writes it. Each one has its own reason, so a test
  can tell that its own cassette answered.

The request hashing and the cassette format come from gen_redaction_cassettes.py.

Run from the repository root:  python3 utils/scripts/gen_aiguard_mcp_sdk_cassettes.py
Add --check to only report drift, without writing anything. ./format.sh --check does this.
"""

from __future__ import annotations

import json
import sys
from http import HTTPStatus
from pathlib import Path

from gen_redaction_cassettes import (
    CASSETTES_DIR,
    FOREIGN_CASSETTES,
    NO_MATCH_REASON,
    _cassette_name,
    _tag_probs_for,
    render_cassette,
)

SIDECAR = Path("tests/ai_guard/mcp_scenarios.json")
OTHER_SIDECARS = {
    Path("tests/ai_guard/redaction_scenarios.json"): "the redaction scenarios",
    Path("tests/ai_guard/extra_tags_scenarios.json"): "the extra_tags scenarios",
}
# Recorded for Test_MCP_ToolCalls::test_mcp_tool_call, which predates this script.
RECORDED_MCP_CASSETTES = {"aiguard_evaluate_post_32dec7d9.json": "Test_MCP_ToolCalls::test_mcp_tool_call"}
# The scenarios below whose cassettes are recorded from the real AI Guard API.
RECORDED_SCENARIOS = frozenset(("RFC_EXAMPLE", "PROVIDER_MANAGED"))

DENY_REASON = "Destructive tool call detected."
MANAGED_BY = frozenset(("client", "provider"))
TRANSPORTS = frozenset(("streamable_http", "sse", "stdio", "in_process", "unknown"))
SERVER_FIELDS = frozenset(("id", "managed_by", "name", "url", "transport", "command", "args", "tools"))


def _tool_call(call_id: str, name: str, arguments: str, server_id: str | None = None) -> dict:
    tool_call: dict = {"id": call_id, "function": {"name": name, "arguments": arguments}}
    if server_id is not None:
        tool_call["mcp"] = {"server_id": server_id}
    return tool_call


# Every scenario produces one cassette and one sidecar entry:
#   messages     what the weblog evaluates
#   mcp_servers  the servers the MCP tool calls of messages reference
#   action       the evaluation outcome the backend returns
#   tags         the attack categories the backend returns (a DENY needs at least one)
SCENARIOS: dict[str, dict] = {
    # The request payload example of the RFC, verbatim: a remote server and a stdio one, both
    # client-managed, and one call to each.
    "RFC_EXAMPLE": {
        "messages": [
            {
                "role": "assistant",
                "tool_calls": [
                    _tool_call("call_123", "atlassian_search_issues", '{"query":"APPSEC"}', "mcp_1"),
                    _tool_call("call_124", "local_search", '{"query":"APPSEC"}', "mcp_2"),
                ],
            }
        ],
        "mcp_servers": [
            {
                "id": "mcp_1",
                "managed_by": "client",
                "name": "atlassian",
                "url": "https://mcp.example.com/mcp",
                "transport": "streamable_http",
                "tools": {"atlassian_search_issues": "search_issues"},
            },
            {
                "id": "mcp_2",
                "managed_by": "client",
                "name": "local-docs",
                "transport": "stdio",
                "command": "uvx",
                "args": ["mcp-example"],
                "tools": {"local_search": "search"},
            },
        ],
        "action": "ALLOW",
        "tags": [],
    },
    # Provider-managed servers, as an application declares them to the OpenAI Responses API: a
    # server_url gives the entry a url, a connector_id leaves only the server_label as its name. The
    # provider has already run the first call, so the history carries its result, and the model now
    # calls the second server.
    "PROVIDER_MANAGED": {
        "messages": [
            {"role": "user", "content": "Find the open APPSEC issues and the runbook that covers them."},
            {
                "role": "assistant",
                "tool_calls": [_tool_call("mcp_68a6102d8948", "search_issues", '{"query":"APPSEC"}', "mcp_1")],
            },
            {
                "role": "tool",
                "tool_call_id": "mcp_68a6102d8948",
                "content": "APPSEC-101: rotate the staging API keys.",
            },
            {
                "role": "assistant",
                "tool_calls": [
                    _tool_call("mcp_91bc7e5a1f03", "search", '{"query":"rotate staging API keys runbook"}', "mcp_2")
                ],
            },
        ],
        "mcp_servers": [
            {
                "id": "mcp_1",
                "managed_by": "provider",
                "name": "atlassian",
                "url": "https://mcp.example.com/mcp",
                "transport": "unknown",
                "tools": {"search_issues": "search_issues"},
            },
            {
                "id": "mcp_2",
                "managed_by": "provider",
                "name": "dropbox",
                "transport": "unknown",
                "tools": {"search": "search"},
            },
        ],
        "action": "ALLOW",
        "tags": [],
    },
    # The in-process example of the RFC: the entry has the configured name, and neither a url nor a
    # command. The ordinary tool call next to the MCP one has no mcp field. The policy denies the
    # MCP tool call, and the DENY evaluation still reports its server.
    "IN_PROCESS": {
        "messages": [
            {"role": "user", "content": "Delete the generated report, then tell me the weather in Paris."},
            {
                "role": "assistant",
                "tool_calls": [
                    _tool_call("call_delete_1", "delete_file", '{"path":"/tmp/report.txt"}', "mcp_1"),
                    _tool_call("call_weather_1", "get_weather", '{"city":"Paris"}'),
                ],
            },
        ],
        "mcp_servers": [
            {
                "id": "mcp_1",
                "managed_by": "client",
                "name": "local-tools",
                "transport": "in_process",
                "tools": {"delete_file": "delete_file"},
            },
        ],
        "action": "DENY",
        "tags": ["destructive-tool-call"],
    },
}


def _check_scenario(name: str, scenario: dict) -> None:
    """Fail on a scenario that the RFC forbids, so that the corpus only holds payloads a tracer may send."""
    assert scenario["action"] == "ALLOW" or scenario["tags"], f"{name}: a {scenario['action']} needs a tag"
    servers: list[dict] = scenario["mcp_servers"]
    assert servers, f"{name}: an empty mcp_servers list is never sent"
    ids = [server["id"] for server in servers]
    assert ids == [f"mcp_{index}" for index in range(1, len(servers) + 1)], (
        f"{name}: servers are numbered mcp_1, mcp_2..."
    )
    for server in servers:
        assert set(server) <= SERVER_FIELDS, f"{name}: unknown fields {set(server) - SERVER_FIELDS}"
        assert server["managed_by"] in MANAGED_BY, f"{name}: managed_by is client or provider"
        assert server["transport"] in TRANSPORTS, f"{name}: unknown transport {server['transport']}"
        assert server["managed_by"] == "client" or server["transport"] == "unknown", (
            f"{name}: the tracer cannot know the transport of a provider-managed server"
        )
        assert any(server.get(field) for field in ("url", "command", "name")), (
            f"{name}: an entry needs a url, a command or a name"
        )

    referenced: dict[str, set[str]] = {server_id: set() for server_id in ids}
    for message in scenario["messages"]:
        for tool_call in message.get("tool_calls", []):
            if "mcp" in tool_call:
                server_id = tool_call["mcp"]["server_id"]
                assert server_id in referenced, f"{name}: {server_id} does not resolve to an entry of mcp_servers"
                referenced[server_id].add(tool_call["function"]["name"])
    for server in servers:
        assert referenced[server["id"]], f"{name}: no tool call references {server['id']}"
        assert set(server["tools"]) == referenced[server["id"]], (
            f"{name}: the tools of {server['id']} are the ones the model called"
        )


def _request_body(scenario: dict) -> str:
    attributes = {
        "messages": scenario["messages"],
        "meta": {"service": "weblog", "env": "system-tests"},
        "mcp_servers": scenario["mcp_servers"],
    }
    return json.dumps({"data": {"attributes": attributes}})


def _reason(name: str, action: str) -> str:
    return f"{DENY_REASON if action == 'DENY' else NO_MATCH_REASON} ({name})"


def _response_body(name: str, scenario: dict) -> str:
    attributes = {
        "action": scenario["action"],
        "is_blocking_enabled": True,
        "reason": _reason(name, scenario["action"]),
        "sds_findings": [],
        "tag_probs": _tag_probs_for(scenario["tags"]),
        "tags": scenario["tags"],
    }
    return json.dumps({"data": {"id": f"mcp-sdk-{name.lower()}", "type": "evaluations", "attributes": attributes}})


def _recorded_reason(name: str, scenario: dict, request_body: str, path: Path) -> str:
    """The reason of the recorded cassette of a scenario, once checked that it answers the scenario as declared."""
    assert path.is_file(), f"{name}: record {path.name} with ./utils/scripts/generate-ai-guard-cassettes.sh"
    cassette = json.loads(path.read_text())
    assert json.loads(cassette["request"]["body"]) == json.loads(request_body), (
        f"{name}: {path.name} records another payload"
    )
    status = cassette["response"]["status"]["code"]
    assert status == HTTPStatus.OK, f"{name}: the backend answered {path.name} with an HTTP {status}"
    attributes = json.loads(cassette["response"]["body"])["data"]["attributes"]
    for field in ("action", "tags"):
        assert attributes[field] == scenario[field], (
            f"{name}: the backend answered {field} {attributes[field]!r}, the scenario declares {scenario[field]!r}"
        )
    return attributes["reason"]


def _owned_by(sidecar: Path) -> set[str]:
    if not sidecar.is_file():
        return set()
    return {
        entry["cassette"]
        for entry in json.loads(sidecar.read_text()).values()
        if isinstance(entry, dict) and "cassette" in entry
    }


def build_corpus(previously_generated: set[str]) -> tuple[dict[str, str], dict[str, dict], list[str]]:
    """Build every cassette and the sidecar in memory, raising on any collision with another test."""
    foreign = dict(FOREIGN_CASSETTES) | RECORDED_MCP_CASSETTES
    for sidecar_path, owner in OTHER_SIDECARS.items():
        foreign |= dict.fromkeys(_owned_by(sidecar_path), owner)
    contents: dict[str, str] = {}
    sidecar: dict[str, dict] = {}
    owners: dict[str, str] = {}
    assert set(SCENARIOS) >= RECORDED_SCENARIOS, f"unknown recorded scenarios {RECORDED_SCENARIOS - set(SCENARIOS)}"
    for name, scenario in SCENARIOS.items():
        _check_scenario(name, scenario)
        request_body = _request_body(scenario)
        cassette = _cassette_name(request_body)
        assert cassette not in owners, f"{name} and {owners[cassette]} collide on {cassette}"
        assert cassette not in foreign, f"{name} sends the same payload as {foreign[cassette]}: change it"
        path = CASSETTES_DIR / cassette
        owners[cassette] = name
        if name in RECORDED_SCENARIOS:
            reason = _recorded_reason(name, scenario, request_body, path)
        else:
            assert not (path.is_file() and cassette not in previously_generated and previously_generated), (
                f"{name} would overwrite {cassette}, which this script did not generate: change its payload"
            )
            contents[cassette] = render_cassette(request_body, _response_body(name, scenario))
            reason = _reason(name, scenario["action"])
        sidecar[name] = {**scenario, "reason": reason, "cassette": cassette}

    # owners holds the recorded cassettes too: they belong to their scenario, so they are never orphans.
    orphans = [name for name in sorted(previously_generated - set(owners)) if (CASSETTES_DIR / name).is_file()]
    return contents, sidecar, orphans


def _render_sidecar(sidecar: dict[str, dict]) -> str:
    return json.dumps(sidecar, indent=2) + "\n"


def _drift(contents: dict[str, str], sidecar: dict[str, dict], orphans: list[str]) -> list[str]:
    differences = [f"{name} (would be deleted)" for name in orphans]
    for name, content in sorted(contents.items()):
        path = CASSETTES_DIR / name
        if not path.is_file():
            differences.append(f"{name} (missing)")
        elif path.read_text() != content:
            differences.append(f"{name} (outdated)")
    if not SIDECAR.is_file() or SIDECAR.read_text() != _render_sidecar(sidecar):
        differences.append(f"{SIDECAR} (outdated)")
    return differences


def main(argv: list[str]) -> int:
    check = "--check" in argv[1:]
    assert CASSETTES_DIR.is_dir(), f"missing {CASSETTES_DIR}; run from repo root"
    contents, sidecar, orphans = build_corpus(_owned_by(SIDECAR))

    if check:
        differences = _drift(contents, sidecar, orphans)
        if differences:
            print("AI Guard SDK MCP fixtures are out of date:")
            for difference in differences:
                print(f"  {difference}")
            return 1
        print(f"{len(sidecar)} scenarios in sync with {SIDECAR}")
        return 0

    for name, content in contents.items():
        (CASSETTES_DIR / name).write_text(content)
    for orphan in orphans:
        (CASSETTES_DIR / orphan).unlink()
        print(f"removed orphan cassette {orphan}")
    SIDECAR.write_text(_render_sidecar(sidecar))

    for name, entry in sidecar.items():
        print(f"{name:20s} -> {entry['cassette']}")
    print(f"\nwrote {len(sidecar)} scenarios -> {SIDECAR}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
