import json
from pathlib import Path
import threading

from utils import features, scenarios
from utils.interfaces._core import ProxyBasedInterfaceValidator


def _write(tmp_path: Path, name: str) -> str:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"log_filename": name, "path": "/"}))
    return str(path)


@scenarios.test_the_test
@features.not_reported
def test_stale_wait_for_function_does_not_wake_up_next_wait(tmp_path: Path) -> None:
    """A data checked by the function of a wait_for that has already finished must not end the next wait_for.

    The ingestion thread reads the wait_for function and calls it outside the lock. If that call returns True
    after its own wait_for has finished, it used to set the event shared with the next wait_for call, which then
    returned True although its own function never matched.
    """
    interface = ProxyBasedInterfaceValidator("test")
    interface.configure(str(tmp_path), replay=False)

    first_scanned = threading.Event()
    stale_call_started = threading.Event()
    release_stale_call = threading.Event()
    second_scanned = threading.Event()
    stale_thread_name = "stale-ingestion"

    def first_function(data: dict) -> bool:
        if data["log_filename"] == "000":
            first_scanned.set()
            return False
        if data["log_filename"] == "002":
            if threading.current_thread().name != stale_thread_name:
                return False
            stale_call_started.set()
            release_stale_call.wait(5)
            return True
        return data["log_filename"] == "001"

    def second_function(_data: dict) -> bool:
        second_scanned.set()
        return False

    interface.ingest_file(_write(tmp_path, "000"))

    first_result: list[bool] = []
    first_wait = threading.Thread(target=lambda: first_result.append(interface.wait_for(first_function, timeout=5)))
    first_wait.start()
    assert first_scanned.wait(5)
    with interface._lock:  # noqa: SLF001 -- released once the first wait_for function is registered
        pass

    # this ingestion reads the first function, and is blocked in it until the second wait_for is registered
    stale_ingestion = threading.Thread(
        target=interface.ingest_file, args=(_write(tmp_path, "002"),), name=stale_thread_name
    )
    stale_ingestion.start()
    assert stale_call_started.wait(5)

    interface.ingest_file(_write(tmp_path, "001"))
    first_wait.join(5)
    assert first_result == [True]

    def release_once_second_wait_is_registered() -> None:
        second_scanned.wait(5)
        with interface._lock:  # noqa: SLF001
            pass
        release_stale_call.set()

    releaser = threading.Thread(target=release_once_second_wait_is_registered)
    releaser.start()

    assert interface.wait_for(second_function, timeout=1) is False

    releaser.join(5)
    stale_ingestion.join(5)
