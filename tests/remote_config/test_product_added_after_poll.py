import base64
import json
from collections.abc import Iterator

from utils import features, interfaces, remote_config, scenarios


def _config_exchanges() -> Iterator[tuple[dict, dict]]:
    """The (request, response) bodies of the tracer's polls, in order"""
    for data in interfaces.library.get_data("/v0.7/config"):
        response = data["response"]["content"]
        # the agent answers with an error text until it is connected to its backend
        yield data["request"]["content"], response if isinstance(response, dict) else {}


def _reported_paths(request: dict) -> set[str]:
    """The config paths the tracer says it has, in its cached target files and in its config states"""
    # a tracer can send null instead of an empty list
    paths = {f["path"] for f in request.get("cached_target_files") or []}
    # the config states only carry the product and the id of the config
    state = request.get("client", {}).get("state", {})
    paths |= {f"datadog/2/{c['product']}/{c['id']}/config" for c in state.get("config_states") or []}
    return paths


def _targets_version(response: dict) -> int:
    return json.loads(base64.b64decode(response["targets"]))["signed"]["version"]


def _wait_for_config(path: str) -> None:
    """Waits, up to remote_config.APPLY_TIMEOUT, for a poll reporting the config. Never fails: the test reports it"""

    def reported(data: dict) -> bool:
        return data["path"] == "/v0.7/config" and path in _reported_paths(data["request"]["content"])

    interfaces.library.wait_for(reported, timeout=remote_config.APPLY_TIMEOUT)


@scenarios.remote_config_product_added_after_poll
@features.remote_config_object_supported
class Test_RemoteConfigProductAddedAfterPoll:
    """The mocked backend holds one state, loaded before the tracer starts and never changed. The agent sends
    nothing to a client reporting the targets version it already has: the files of a product the tracer adds after
    its first answered poll only arrive if the tracer asks for all targets again.
    """

    def _assert_config_delivered(self, path: str) -> None:
        exchanges = list(_config_exchanges())
        assert any(path in _reported_paths(request) for request, _ in exchanges), f"The tracer never reported {path}"

        # the backend never moved: a config can't have been delivered by a later state
        versions = {_targets_version(response) for _, response in exchanges if response}
        assert versions == {scenarios.remote_config_product_added_after_poll.state_version}, (
            f"Unexpected targets versions: {versions}"
        )

    def setup_asm_config_delivered(self):
        _wait_for_config(scenarios.remote_config_product_added_after_poll.asm_path)

    def test_asm_config_delivered(self):
        self._assert_config_delivered(scenarios.remote_config_product_added_after_poll.asm_path)

    def setup_live_debugging_config_delivered(self):
        _wait_for_config(scenarios.remote_config_product_added_after_poll.live_debugging_path)

    def test_live_debugging_config_delivered(self):
        self._assert_config_delivered(scenarios.remote_config_product_added_after_poll.live_debugging_path)

    def setup_ffe_config_delivered(self):
        _wait_for_config(scenarios.remote_config_product_added_after_poll.ffe_flags_path)

    def test_ffe_config_delivered(self):
        self._assert_config_delivered(scenarios.remote_config_product_added_after_poll.ffe_flags_path)

    def setup_new_product_requests_all_targets(self):
        _wait_for_config(scenarios.remote_config_product_added_after_poll.asm_path)
        _wait_for_config(scenarios.remote_config_product_added_after_poll.live_debugging_path)

    def test_new_product_requests_all_targets(self):
        """A poll listing a product the last answered poll did not list must report targets version 0"""
        # the agent compares the products with the ones of the same client, so a client is tracked on its own
        answered_products: dict[str, set[str]] = {}
        checked = set()

        for request, response in _config_exchanges():
            client = request["client"]
            products = set(client.get("products", []))
            previous = answered_products.get(client["id"])
            added = products - previous if previous is not None else set()
            if added:
                version = client["state"].get("targets_version", 0)
                assert version == 0, (
                    f"Products {sorted(added)} were added but the poll reported targets_version {version}"
                )
                checked |= added
            if response:
                answered_products[client["id"]] = products

        assert checked & {"ASM", "LIVE_DEBUGGING"}, (
            f"No product was added after an answered poll, got {sorted(checked)}"
        )
