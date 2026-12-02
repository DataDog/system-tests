"""Fresh-process probe for the proposed FFL-3848 public rules-provider APIs."""

import atexit
from concurrent.futures import ThreadPoolExecutor
import http.client
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from typing import Any
from typing import Optional


def invoke(options: dict[str, Any]) -> dict[str, Any]:
    """Do not inherit ddtrace-run's bootstrap path or its initialized provider."""
    env = dict(os.environ)
    for name in ("PYTHONPATH", "PYTHONSTARTUP", "PYTHONINSPECT"):
        env.pop(name, None)
    process = subprocess.run(
        [sys.executable, "-I", str(Path(__file__).resolve()), json.dumps(options)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    result = json.loads(process.stdout)
    if not isinstance(result, dict):
        raise ValueError("Standalone FFE provider returned a non-object response")
    return result


class NetworkObserver:
    def __init__(self) -> None:
        self.http_requests = 0
        self.network_attempts = 0

    def audit(self, event: str, _args: tuple[Any, ...]) -> None:
        if event == "socket.connect":
            self.network_attempts += 1
            raise RuntimeError("Offline provider attempted a network connection")

    def reject_http(self, *_args: Any, **_kwargs: Any) -> None:
        self.http_requests += 1
        raise RuntimeError("Offline provider attempted an HTTP request")

    def install(self) -> None:
        # A fresh child owns these irreversible guards, installed before SDK imports.
        sys.addaudithook(self.audit)
        http.client.HTTPConnection.putrequest = self.reject_http


def run_probe(options: dict[str, Any], observer: NetworkObserver) -> dict[str, Any]:
    operation = options["operation"]
    if operation not in (
        "baseline-bootstrap",
        "baseline-roundtrip",
        "baseline-invalid-codec",
        "baseline-isolation",
        "baseline-evaluate",
        "baseline-update",
    ):
        raise ValueError("Unsupported standalone Python provider operation")
    from openfeature import api
    from openfeature.evaluation_context import EvaluationContext
    from openfeature.event import EventDetails, ProviderEvent

    # Missing public APIs must fail; do not substitute internal providers.
    from ddtrace.openfeature import DatadogCoreProvider, configuration_from_string, configuration_to_string

    configuration = configuration_from_string(options["wire"])
    serialized = None
    if operation == "baseline-roundtrip":
        serialized = configuration_to_string(configuration)
        configuration = configuration_from_string(serialized)
    provider = DatadogCoreProvider(configuration)
    register = getattr(api, "set_provider_and_wait", api.set_provider)
    register(provider, domain="offline-provider")
    client = api.get_client("offline-provider")
    events = {"errorEvents": 0, "configurationChangedEvents": 0}

    def record_error(_: EventDetails) -> None:
        events["errorEvents"] += 1

    def record_change(_: EventDetails) -> None:
        events["configurationChangedEvents"] += 1

    client.add_handler(ProviderEvent.PROVIDER_ERROR, record_error)
    client.add_handler(ProviderEvent.PROVIDER_CONFIGURATION_CHANGED, record_change)

    def status() -> str:
        return client.get_provider_status().value

    def evaluate(target: Any, context: dict[str, Any], query: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        query = query if query is not None else {"type": "boolean", "flagKey": "test-flag", "defaultValue": False}
        method = {
            "boolean": target.get_boolean_details,
            "string": target.get_string_details,
            "integer": target.get_integer_details,
            "number": target.get_float_details,
            "object": target.get_object_details,
        }[query["type"]]
        details = method(
            query["flagKey"],
            query["defaultValue"],
            EvaluationContext(
                targeting_key=context["targetingKey"],
                attributes={key: value for key, value in context.items() if key != "targetingKey"},
            ),
        )
        metadata = dict(details.flag_metadata or {})
        # The Python provider uses allocation_key; the shared probe uses Node's alias.
        if "allocation_key" in metadata:
            metadata["__dd_allocation_key"] = metadata.pop("allocation_key")
        return {
            "value": details.value,
            "variant": details.variant,
            "reason": getattr(details.reason, "value", details.reason),
            "errorCode": getattr(details.error_code, "value", details.error_code),
            "flagMetadata": metadata,
        }

    startup = {"status": status(), "hooks": len(provider.get_provider_hooks()), "httpRequests": observer.http_requests}
    contexts = options["contexts"]
    outcome: dict[str, Any]
    try:
        if operation in ("baseline-bootstrap", "baseline-roundtrip"):
            with ThreadPoolExecutor(max_workers=4) as executor:
                results = list(executor.map(lambda context: evaluate(client, context), contexts))
            outcome = {"startup": startup, "results": results}
            if operation == "baseline-roundtrip":
                outcome.update(serialized=serialized, restored=configuration_to_string(provider.get_configuration()))
        elif operation == "baseline-invalid-codec":
            rejected = []
            for wire in options["invalidWires"]:
                before = configuration_to_string(provider.get_configuration())
                error_name = None
                try:
                    provider.set_configuration(configuration_from_string(wire))
                except Exception as error:
                    error_name = type(error).__name__
                rejected.append(
                    {
                        "errorName": error_name,
                        "status": status(),
                        **events,
                        "unchanged": configuration_to_string(provider.get_configuration()) == before,
                        "result": evaluate(client, contexts[0]),
                    }
                )
            outcome = {"startup": startup, "rejected": rejected}
        elif operation == "baseline-evaluate":
            queries = options["queries"]
            outcome = {
                "startup": startup,
                "results": [evaluate(client, query["context"], query) for query in queries],
            }
        elif operation == "baseline-update":
            notifications: list[dict[str, Any]] = []

            def capture_change(_: EventDetails) -> None:
                notifications.append({"status": status(), "result": evaluate(client, contexts[0])})

            client.add_handler(ProviderEvent.PROVIDER_CONFIGURATION_CHANGED, capture_change)
            before = evaluate(client, contexts[0])
            provider.set_configuration(configuration_from_string(options["replacementWire"]))
            after = evaluate(client, contexts[0])
            snapshot = configuration_to_string(provider.get_configuration())
            invalid_rejected = False
            try:
                provider.set_configuration(configuration_from_string("private-invalid-wire"))
            except ValueError:
                invalid_rejected = True
            unchanged = configuration_to_string(provider.get_configuration()) == snapshot
            after_invalid = evaluate(client, contexts[0])
            after_invalid_status = status()
            provider.set_configuration(configuration_from_string(options["wire"]))
            outcome = {
                "startup": startup,
                "before": before,
                "after": after,
                "invalidRejected": invalid_rejected,
                "unchanged": unchanged,
                "afterInvalid": after_invalid,
                "afterInvalidStatus": after_invalid_status,
                "rollback": evaluate(client, contexts[0]),
                "notifications": notifications,
            }
        else:
            second = DatadogCoreProvider(configuration_from_string(options["replacementWire"]))
            register(second, domain="other-provider")
            other = api.get_client("other-provider")

            def both() -> list[list[dict[str, Any]]]:
                return [[evaluate(target, context) for context in contexts] for target in (client, other)]

            before = both()
            provider.set_configuration(configuration_from_string(options["replacementWire"]))
            after_first = both()
            second.set_configuration(configuration_from_string(options["wire"]))
            outcome = {"startup": startup, "before": before, "afterFirst": after_first, "afterSecond": both()}
        outcome["status"] = status()
        outcome.update(events)
        outcome["versions"] = {"python": platform.python_version(), "tracer": version("ddtrace")}
        return outcome
    finally:
        api.shutdown()


def main() -> None:
    observer = NetworkObserver()
    observer.install()
    outcome = None

    def report() -> None:
        if outcome is not None:
            print(
                json.dumps(
                    {**outcome, "httpRequests": observer.http_requests, "networkAttempts": observer.network_attempts}
                )
            )

    # SDK exit handlers run first, so deferred connections remain observable.
    atexit.register(report)
    outcome = run_probe(json.loads(sys.argv[1]), observer)


if __name__ == "__main__":
    main()
