# Integration Frameworks Testing

Integration frameworks testing is a mix of parametric library testing with weblogs for coordinating framework installation (e.g. LLM client frameworks like OpenAI, or DB client frameworks like Postgres).

## Running the tests

```bash
./build.sh python
./run.sh INTEGRATION_FRAMEWORKS -L python --weblog openai-py@2.0.0 tests/integration_frameworks/llm/openai/test_openai_apm.py -vv
```

which will run the tests for all frameworks.

## Generating cassettes

To generate cassettes for a given framework, run the following command, making sure to include the relevant weblog (e.g. `openai-py@2.0.0`):

```bash
./utils/scripts/generate-integration-framework-cassettes.sh --weblog openai-py@2.0.0
```

which will run the tests without caring about the test assertions, and will enforce proper API keys to generate the cassettes one time.

The AI Guard MCP cassettes (`test_ai_guard_openai_mcp_*` and `test_ai_guard_anthropic_mcp_connector_*`) are not recorded: `utils/scripts/gen_aiguard_mcp_cassettes.py` writes them from request bodies taken from the MCP RFC, and `./format.sh` checks them. The exceptions are the tests listed in its `RECORDED_TESTS`: they call a public MCP server and are recorded with the command above. When a recorded test sends another request, delete its cassettes and record it again, as a recording never replaces the previous files.

## Anthropic weblog: `POST /mcp/create`

Used by the AI Guard MCP tests (`tests/integration_frameworks/llm/anthropic/test_anthropic_ai_guard_mcp.py`). The weblog starts a stdio MCP echo server, calls `messages.create` with the request tools plus the tools of that server, then runs each MCP `tool_use` of the response on the server.

Request body:

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `model` | string | required | Model of the `messages.create` call. |
| `messages` | list | required | Messages of the `messages.create` call. |
| `parameters` | object | required | Extra `messages.create` arguments, such as `max_tokens`. |
| `tools` | list | `[]` | Tools sent next to the MCP tools of the echo server. |
| `command_path` | boolean | `false` | When `true`, the echo server is started with the absolute path of the `python` interpreter instead of the bare `python` command. |

The echo server is always started as `python -m integration_frameworks.mcp_echo_server --token <secret>` with a secret in its environment, so tests can check that neither reaches AI Guard.

Response: `{"response": <messages.create response>, "tool_results": [{"tool_use_id": ..., "content": ...}]}`. The endpoint returns HTTP 501 when the Anthropic SDK has no MCP helpers (`anthropic<0.84.0`), and HTTP 500 when `command_path` is set but no absolute path to `python` is found.

## Anthropic weblog: `POST /beta/create`

Used by the AI Guard MCP connector tests (the `Test_AnthropicAiGuardMcpConnector*` classes of `tests/integration_frameworks/llm/anthropic/test_anthropic_ai_guard_mcp.py`). The weblog calls `messages.create` of the beta Messages API (`client.beta.messages.create`), which has the MCP connector: Anthropic itself calls the MCP servers that the request declares in `mcp_servers`.

Request body:

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `model` | string | required | Model of the `messages.create` call. |
| `messages` | list | required | Messages of the `messages.create` call. |
| `parameters` | object | required | Extra `messages.create` arguments, such as `max_tokens`, `mcp_servers` and `betas` (for example `["mcp-client-2025-04-04"]`, sent in the `anthropic-beta` header). |

Response: `{"response": <messages.create response>}`.

## openai-agents weblog: `POST /mcp/run`

Used by the AI Guard MCP tests (`tests/integration_frameworks/llm/openai_agents/test_openai_agents_ai_guard_mcp.py`). The weblog starts a stdio MCP server named `atlassian`, with one tool, `search_issues`, then runs `Runner.run` with an agent whose tools are the tools of that server.

Request body:

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `model` | string | required | Model of the agent. |
| `input` | string | required | Input of `Runner.run`. |
| `include_server_in_tool_names` | boolean | `false` | When `true`, the agent includes the server name in the tool names, so the model calls `mcp_atlassian__search_issues` instead of `search_issues`. |

The server is started as `python -m integration_frameworks.mcp_issues_server`.

Response: `{"final_output": ..., "tool_calls": [{"call_id": ..., "name": ..., "arguments": ...}], "tool_outputs": [{"call_id": ..., "output": ...}]}`: the tool calls of the run, with the name the model called, and the outputs of the tools.
