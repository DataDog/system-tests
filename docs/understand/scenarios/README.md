In system-tests, a scenario is a set of:

* a tested architecture, which can be a set of docker containers, a single container, or even nothing
* a list of setup executed on this tested architecture
* and a list of test

## How to identify a scenario?

Every scenario is identified by a unique identifier in capital letters, like `APPSEC_IP_BLOCKING_FULL_DENYLIST`. To specify a scenario, simply use its name after `run.sh`:

```bash
./run.sh APPSEC_IP_BLOCKING_FULL_DENYLIST
```

If no scenario is specified, the `DEFAULT` scenario is executed.

## How to define a tested architecture?

Scenario's architecture is defined in python, in the file `utils/_context/scenarios/__init__.py`. Most of them are based on `EndToEndScenario` class. It spawns a container with an weblog (shipping a datadog tracer), a container with an datadog agent, and a proxy that spies everything coming from tracer and agent. Optionally, some other containers can be added (mostly databases).

## How to define setup?

A setup is a class method with the same name of a test method. They are all executed before any test starts. If a test is not executed (whatever the reason), the setup method won't be executed.

## How to define test executed by a scenario

The `scenarios` singleton is available under `utils` module. It exposes decorators with  all possible scenarios. Simply decorate your test class/method with it :

```python
@scenarios.my_scenario
class Test_Something:
    ...
```

## Scenarios

System-tests contains various testing scenarios; the two most commonly used are called "End-To-End" and "Parametric."

### End to end scenarios

Based on the class `EndToEndScenario`, they spawn a "weblog" HTTP server designed to mimic customer applications with automatic instrumentation, a "test-agent" to mimic the Datadog Agent, and communication with the Datadog backend via a proxy. The `DEFAULT` scenario is the main scenario of system tests, and is in this family.

End-To-End scenarios are good for testing real-world scenarios -- they support the full lifecycle of a trace (hence the name, "End-To-End"). Use End-To-End scenarios to test tracing integrations, security products, profiling, dynamic instrumentation, and more. When in doubt, use end-to-end.

### Parametric scenario

Parametric scenarios are designed to validate tracer and span interfaces. They are more lightweight and support testing features with many input parameters. They should be used to test operations such as creating spans, setting tags, setting links, injecting/extracting http headers, getting tracer configurations, etc. You can find dedicated parametric instructions in [parametric.md](parametric.md).

### SSI scenarios

Single Step Instrumentation (SSI) injects a Datadog tracer without application
code changes. This repository also uses the terms **onboarding**,
**auto-injection**, and **library injection**.

Start with the [SSI quick start](../../execute/ssi.md). It helps you choose and
run a test suite.

| Test suite | Purpose | Reference |
| --- | --- | --- |
| AWS SSI | Test host and container injection on real EC2 virtual machines | [AWS SSI](onboarding.md) |
| Docker SSI | Run fast injection checks in local Docker containers | [Docker SSI](docker_ssi.md) |
| K8s library injection | Test the normal Kubernetes injection flow | [K8s library injection](k8s_lib_injection.md) |
| K8s injector-dev | Test changes that need the `injector-dev` tool | [K8s injector-dev](k8s_injector_dev.md) |

### AI Guard scenario

The `AI_GUARD` scenario tests the [AI Guard SDK](https://docs.datadoghq.com/security/ai_guard/) integration across tracer libraries. It uses a VCR cassettes container to replay pre-recorded AI Guard API responses, validating evaluation actions (ALLOW, DENY, ABORT), span metadata, sensitive data scanning, and multi-modal content handling. See [ai_guard.md](ai_guard.md) for details.

### Thread context sharing scenario

The `THREAD_CONTEXT_SHARING` scenario runs the agent with CWS (Cloud Workload Security), and checks that security events triggered by the weblog carry the trace context of the active span. It needs the docker daemon to run on the instrumented kernel, with an opt-in for Kata docker-in-docker environments. See [thread_context_sharing.md](thread_context_sharing.md) for details.

### IPv6 scenario

The `IPV6` scenario sets up an IPv6 docker network and uses an IPv6 address as DD_AGENT_HOST to verify that the library is able to communicate to the agent using an IPv6 address. It does not use a proxy between the lib and the agent to not interfere at any point here, so all assertions must be done on the outgoing traffic from the agent.

Please note that it requires the docker daemon to support IPv6. It should be ok on Linux CI and Mac OS, but has not been tested on Windows.

A user has seen his network function altered after running it on a linux laptop (to be investigated). If it happen, `docker network prune` may solve the issue.

### UDS scenario

The `UDS` scenario enables `use_uds=True` on an end-to-end scenario to verify agent/library communication over Unix Domain Sockets (`/var/run/datadog/apm.socket` for APM traces/telemetry and `/var/run/datadog/dsd.socket` for DogStatsD metrics). The proxy owns both sockets in a shared volume and forwards traffic through its standard HTTP/UDP pipelines so all validation interfaces work just like in TCP scenarios.

### Go proxies (Envoy, HAProxy, and APIM) scenario

```mermaid
flowchart LR
%% Nodes
    A("Test runner")
    B("Proxy (Envoy or HAProxy)")
    C("Go security processor")
    D("http-app<br/>:8080")
    E("apim-gateway<br/>(shim, :80 -> host 127.0.0.1:7777)")
    F("apim-callout<br/>(POST :8080, health :8081)<br/>library under test")
    G("Proxy")
    H("Agent")
    I("Backend")

%% Edge connections between nodes
    A --> B --> D
    B --> C --> B
    A --> E
    E --> D
    E --> F
    C --> G
    F --> G --> H --> I
    %% D -- Mermaid js --> I --> J
```

For a proxy variant with `build_mode: none`, there is nothing to build: run `./utils/scripts/load-binary.sh golang` to write the image pointers, then `./run.sh <SCENARIO> --weblog <variant>`.

## Scenario lifecycle

System tests spawn several services before starting. Here is the lifecycle:

1. Starts agent proxy and library proxy
1. Starts runner => the runner will spy communication thanks to proxies, and will start tests only when all components are up and running
1. Starts agent
1. Starts weblog
1. Execute tests
1. Exports all images logs
1. End of process

---

## See also

- [How to run a scenario](../../execute/run.md) -- running tests and selecting scenarios
- [How to add a new scenario](../../edit/scenarios.md) -- creating a new scenario
- [Architecture overview](../architecture.md) -- how the test components fit together
- [Weblogs](../weblogs/README.md) -- the test applications used across scenarios
- [Back to documentation index](../../README.md)
