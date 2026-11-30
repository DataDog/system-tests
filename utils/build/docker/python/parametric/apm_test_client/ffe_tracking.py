"""Optional tracking through public SDK hooks and the configured test Agent."""

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any


def invoke(options: dict[str, Any]) -> dict[str, Any]:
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
        raise ValueError("Standalone FFE tracking returned a non-object response")
    return result


def run_probe(options: dict[str, Any]) -> dict[str, Any]:
    scenario = options["scenario"]
    if scenario not in ("switches", "generations", "ownership", "late-error"):
        raise ValueError("Unsupported standalone Python tracking scenario")
    from openfeature import api
    from openfeature.evaluation_context import EvaluationContext
    from openfeature.hook import Hook
    from ddtrace.openfeature import DataDogCoreProvider, configuration_from_string, create_datadog_tracking_hooks

    class Reject(Hook):
        def after(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("private-application-hook-error")

    tracking = create_datadog_tracking_hooks(
        exposure_logging=options.get("exposureLogging", True),
        evaluation_logging=options.get("evaluationLogging", True),
    )
    provider = DataDogCoreProvider(configuration_from_string(options["wire"]), hooks=tracking.hooks)
    register = getattr(api, "set_provider_and_wait", api.set_provider)
    register(provider, domain="tracked-core")
    client = api.get_client("tracked-core")

    def evaluate(
        target: Any = client, *, flag: str = "test-flag", subject: str = "subject-us", fail: bool = False
    ) -> dict[str, Any]:
        details = target.get_boolean_details(
            flag,
            False,
            EvaluationContext(
                targeting_key=subject,
                attributes={"country": "US", "dd_assignment_token": "private-tracking-token"},
            ),
            hooks=[Reject()] if fail else [],
        )
        return {
            "value": details.value,
            "variant": details.variant,
            "reason": getattr(details.reason, "value", details.reason),
            "errorCode": getattr(details.error_code, "value", details.error_code),
        }

    try:
        # Registered but uninitialized hooks must neither emit nor consume dedup state.
        before = evaluate()
        tracking.initialize()
        tracking.initialize()
        if scenario == "switches":
            results = [evaluate() for _ in range(10)]
            quiet = evaluate(flag="quiet-flag")
            zero_serial = evaluate(flag="zero-serial-flag")
            missing = evaluate(flag="private-missing-flag")
            mismatch = client.get_string_details(
                "test-flag", "default", EvaluationContext(targeting_key="subject-us", attributes={"country": "US"})
            )
            outcome = {
                "results": results,
                "quiet": quiet,
                "zeroSerial": zero_serial,
                "missing": missing,
                "mismatch": {
                    "value": mismatch.value,
                    "errorCode": getattr(mismatch.error_code, "value", mismatch.error_code),
                },
            }
        elif scenario == "generations":
            phases = [[evaluate(), evaluate()]]
            for wire in (options["wire"], options["replacementWire"], options["wire"]):
                provider.set_configuration(configuration_from_string(wire))
                phases.append([evaluate(), evaluate()])
            outcome = {"phases": phases}
        elif scenario == "ownership":
            other = DataDogCoreProvider(configuration_from_string(options["wire"]), hooks=tracking.hooks)
            register(other, domain="other-tracked-core")
            other_client = api.get_client("other-tracked-core")
            first = evaluate()
            provider.shutdown()
            outcome = {"first": first, "survivor": evaluate(other_client, subject="surviving-subject")}
            client = other_client
        else:
            outcome = {"failed": evaluate(fail=True), "retry": evaluate(), "duplicate": evaluate()}
        tracking.shutdown()
        tracking.shutdown()
        outcome.update(
            before=before,
            status=client.get_provider_status().value,
            afterShutdown=evaluate(client, subject="after-shutdown-subject"),
        )
        return outcome
    finally:
        tracking.shutdown()
        api.shutdown()


if __name__ == "__main__":
    print(json.dumps(run_probe(json.loads(sys.argv[1]))))
