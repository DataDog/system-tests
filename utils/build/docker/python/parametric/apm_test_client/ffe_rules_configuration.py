"""One-shot rules fetching through the public SDK and its real native HTTP client."""

import json
import logging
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
        raise ValueError("Standalone FFE fetch returned a non-object response")
    return result


def fetch(options: dict[str, Any]) -> dict[str, Any]:
    from ddtrace.openfeature import ConfigurationFetchError, configuration_to_string, fetch_rules_configuration

    aliases = {
        "distributionChannel": "distribution_channel",
        "apiKey": "api_key",
        "clientToken": "client_token",
        "flagSelection": "flag_selection",
        "timeoutMs": "timeout_ms",
    }
    arguments = {aliases.get(key, key): value for key, value in options.items()}
    arguments.setdefault("site", os.environ.get("SYSTEM_TESTS_FFE_RULES_SITE", "datadoghq.com"))
    selection = arguments.get("flag_selection")
    if isinstance(selection, dict):
        arguments["flag_selection"] = {
            "key_patterns" if key == "keyPatterns" else key: value for key, value in selection.items()
        }
    diagnostics: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            diagnostics.append(record.getMessage())

    logger = logging.Logger("system-tests-standalone-rules")
    logger.addHandler(Capture())
    try:
        configuration = fetch_rules_configuration(**arguments, logger=logger)
        return {"wire": configuration_to_string(configuration), "diagnostics": diagnostics}
    except ConfigurationFetchError as error:
        return {
            "error": {"name": type(error).__name__, "code": error.code, "message": str(error), "status": error.status},
            "diagnostics": diagnostics,
        }


if __name__ == "__main__":
    print(json.dumps(fetch(json.loads(sys.argv[1]))))
