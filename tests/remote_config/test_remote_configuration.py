# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

import itertools
import json
from collections import defaultdict
import semantic_version

from utils import (
    ValidationError,
    bug,
    context,
    interfaces,
    irrelevant,
    rfc,
    scenarios,
    weblog,
    features,
    remote_config,
    logger,
)


@rfc("https://docs.google.com/document/d/1bUVtEpXNTkIGvLxzkNYCxQzP2X9EK9HMBLHWXr_5KLM/edit#heading=h.vy1jegxy7cuc")
@features.remote_config_object_supported
class Test_NoError:
    """A library should apply with no error all remote config payload."""

    def test_no_error(self):
        def no_error(data: dict):
            config_states = (
                data.get("request", {}).get("content", {}).get("client", {}).get("state", {}).get("config_states", {})
            )

            for state in config_states:
                error = state.get("apply_error", None)
                if error is not None and error != "":  # Allow unset or empty string
                    raise Exception(f"Error in remote config application: {error}")

        interfaces.library.validate_all_remote_configuration(no_error, allow_no_data=True)


@rfc("https://docs.google.com/document/d/1u_G7TOr8wJX0dOM_zUDKuRJgxoJU_hVTd5SeaMucQUs/edit#heading=h.octuyiil30ph")
@features.remote_config_object_supported
class RemoteConfigurationFieldsBasicTests:
    """Misc tests on fields and values on remote configuration requests"""

    @staticmethod
    def response_has_been_overwritten(data: dict) -> bool:
        # For legacy API send_sequential_commands
        return any(name == "st-proxy-overwrite-rc-response" for name, _ in data["response"]["headers"])

    def assert_client_fields(self):
        """Ensure that the Client field is appropriately filled out in update requests"""

        def validator(data: dict):
            client = data["request"]["content"]["client"]
            client_tracer = client["client_tracer"]

            assert "is_agent" not in client or client["is_agent"] is False, (
                "'client.is_agent' MUST either NOT be set or set to false"
            )
            assert "client_agent" not in client, "'client.client_agent' must NOT be set"
            assert client["id"] != client_tracer["runtime_id"], (
                "'client.id' and 'client.client_tracer.runtime_id' must be distinct"
            )

        interfaces.library.validate_all_remote_configuration(validator=validator, allow_no_data=True)


def dict_is_included(sub_dict: dict, main_dict: dict):
    """Returns true if every field/values in sub_dict are in main_dict"""

    for key, value in sub_dict.items():  # noqa: SIM110 (it's more clear like that)
        if key not in main_dict or value != main_dict[key]:
            return False

    return True


def dict_is_in_array(needle: dict, haystack: list, *, allow_additional_fields: bool = True):
    """Returns true is needle is contained in haystack.
    If allow_additional_field is true, needle can contains less field than the one in haystack
    """

    for item in haystack:
        if dict_is_included(needle, item):
            if allow_additional_fields or len(needle) == len(item):
                return True

    return False


def rc_check_request(data: dict, expected: dict, *, caching: bool, previous_products: set[str] | None = None):
    """Checks a request against the expected one. previous_products are the products listed by the previous request"""
    content = data["request"]["content"]
    client_state = content["client"]["state"]
    expected_client_state = expected["client"]["state"]

    try:
        # verify that the tracer properly updated the TUF targets version,
        # if it's not included we assume it to be 0 in the agent.
        # Our test suite will always emit SOMETHING for this
        expected_targets_version = expected_client_state.get("targets_version")

        # The agent only sends configs when the reported version differs from its latest one, whatever products
        # are listed. A request that adds a product must then report 0, or it never gets the configs of that product.
        added_products = (
            set(content["client"].get("products", [])) - previous_products if previous_products is not None else set()
        )
        if added_products:
            expected_targets_version = 0

        targets_version = client_state.get("targets_version", 0)
        assert targets_version == expected_targets_version, (
            f"targetsVersion was expected to be {expected_targets_version}, not {targets_version}"
            + (
                f" (the request adds the products {sorted(added_products)}, so it must report 0)"
                if added_products
                else ""
            )
        )

        # verify that the tracer is properly storing and reporting on its config state
        expected_config_states = expected_client_state.get("config_states")
        config_states = client_state.get("config_states")

        if expected_config_states is None and (config_states is not None and len(config_states) > 0):
            raise ValidationError(
                "client is not expected to have stored config but is reporting stored configs",
                extra_info={"observed_config_states": config_states},
            )

        if expected_config_states is not None and config_states is None:
            raise ValidationError(
                "client is expected to have stored confis but isn't reporting any",
                extra_info={"expected_config_states": expected_config_states, "observed_client_state": client_state},
            )

        if config_states is not None and expected_config_states is not None:
            assert len(config_states) == len(expected_config_states), (
                "client reporting more or less configs than expected"
            )

            for state in expected_config_states:
                if not dict_is_in_array(state, config_states, allow_additional_fields=True):
                    raise ValidationError(
                        "A config state is missing in config_states property",
                        extra_info={"expected_config_state": state, "observed_config_states": config_states},
                    )

        if not caching:
            # if a tracer decides to not cache target files, they are not supposed to fill out cached_target_files
            assert not content.get("cached_target_files", []), (
                "tracers not opting into caching target files must NOT populate cached_target_files in requests"
            )
        else:
            expected_cached_target_files = expected.get("cached_target_files")
            cached_target_files = content.get("cached_target_files")

            if (
                expected_cached_target_files is None
                and cached_target_files is not None
                and len(cached_target_files) != 0
            ):
                raise Exception(
                    f"client is not expected to have cached config but is reporting cached config: {cached_target_files}"
                )

            if expected_cached_target_files is not None and cached_target_files is None:
                raise Exception(
                    "client is expected to have cached config but did not include the cached_target_files field"
                )

            if expected_cached_target_files is not None:
                # Make sure the client reported all of the expected files
                for file in expected_cached_target_files:
                    if file not in cached_target_files:
                        raise ValidationError(
                            f"{file} should be in cached_target_files property: {cached_target_files}",
                            extra_info=content,
                        )

                # Make sure the client isn't reporting any extra cached files
                for file in cached_target_files:
                    if file not in expected_cached_target_files:
                        raise ValidationError(f"{file} should not be in cached_target_files", extra_info=content)
    except Exception as e:
        e.args += (expected.get("test_description", "No description"),)
        raise


@rfc("https://docs.google.com/document/d/1u_G7TOr8wJX0dOM_zUDKuRJgxoJU_hVTd5SeaMucQUs/edit#heading=h.octuyiil30ph")
@scenarios.remote_config_mocked_backend_asm_features
@features.appsec_onboarding
class Test_RemoteConfigurationUpdateSequenceFeatures(RemoteConfigurationFieldsBasicTests):
    """Tests that over a sequence of related updates, tracers follow the RFC for the Features product"""

    request_number = 0
    python_request_number = 0

    def setup_tracer_update_sequence(self):
        with open("tests/remote_config/rc_mocked_responses_asm_features.json", "r", encoding="utf-8") as f:
            payloads = json.load(f)

        with open("tests/remote_config/rc_expected_requests_asm_features.json", "r", encoding="utf-8") as f:
            expected_requests = json.load(f)

        remote_config.send_sequential_commands(payloads, expected_requests=expected_requests)

    @bug(
        context.library >= "java@1.4.0" and context.agent_version < "1.8.0" and context.appsec_rules_file is not None,
        reason="APMRP-360",  # ASM_FEATURES was not subscribed when a custom rules file was present
    )
    def test_tracer_update_sequence(self):
        """Test update sequence, based on a scenario mocked in the proxy"""

        with open("tests/remote_config/rc_expected_requests_asm_features.json", encoding="utf-8") as f:
            asm_features_expected_requests = json.load(f)

        self.assert_client_fields()
        previous_products: set[str] | None = None

        def validate(data: dict) -> bool:
            """Helper to validate config request content"""
            nonlocal previous_products

            if not self.response_has_been_overwritten(data):
                return False

            logger.info(f"validating request number {self.request_number}")
            rc_check_request(
                data,
                asm_features_expected_requests[self.request_number],
                caching=True,
                previous_products=previous_products,
            )
            previous_products = set(data["request"]["content"]["client"].get("products", []))

            self.python_request_number += 1
            if (
                context.library == "python"
                and str(context.library) < "python@1.14.0rc2"
                and context.weblog_variant != "uwsgi-poc"
            ):
                if self.python_request_number % 2 == 0:
                    self.request_number += 1
            else:
                self.request_number += 1

            return self.request_number >= len(asm_features_expected_requests)

        interfaces.library.validate_one_remote_configuration(validator=validate)


@scenarios.remote_config_mocked_backend_asm_features
@features.remote_config_object_supported
class Test_RemoteConfigurationExtraServices:
    """Tests that extra services are sent in the RC message"""

    def setup_tracer_extra_services(self):
        self.r_outgoing = weblog.get("/createextraservice?serviceName=extraVegetables")

        def remote_config_asm_extra_services_available(data: dict):
            if data["path"] == "/v0.7/config":
                client_tracer = data.get("request", {}).get("content", {}).get("client", {}).get("client_tracer", {})
                if "extra_services" in client_tracer:
                    extra_services = client_tracer["extra_services"]

                    if extra_services is not None and "extraVegetables" in extra_services:
                        return True

                return False

            return None

        interfaces.library.wait_for(remote_config_asm_extra_services_available, timeout=30)

    def test_tracer_extra_services(self):
        """Test extra services field"""

        # filter extra services
        extra_services = []
        for data in interfaces.library.get_data():
            if data["path"] == "/v0.7/config":
                client_tracer = data["request"]["content"]["client"]["client_tracer"]
                if "extra_services" in client_tracer:
                    extra_services.append(client_tracer["extra_services"] or [])
        assert self.r_outgoing.status_code == 200
        assert extra_services, "extra_services not found"
        extra_services = list(itertools.dropwhile(lambda es: "extraVegetables" not in es, extra_services))
        assert extra_services, "no extra_services contains extraVegetables"
        assert all("extraVegetables" in es for es in extra_services), (
            "extraVegetables is not found in all requests after it was initially added"
        )


@rfc("https://docs.google.com/document/d/1u_G7TOr8wJX0dOM_zUDKuRJgxoJU_hVTd5SeaMucQUs/edit#heading=h.octuyiil30ph")
@scenarios.remote_config_mocked_backend_live_debugging
@features.remote_config_object_supported
class Test_RemoteConfigurationUpdateSequenceLiveDebugging(RemoteConfigurationFieldsBasicTests):
    """Tests that over a sequence of related updates, tracers follow the RFC for the Live Debugging product"""

    def setup_tracer_update_sequence(self):
        with open("tests/remote_config/rc_mocked_responses_live_debugging.json", "r", encoding="utf-8") as f:
            probe_sets = json.load(f)

        with open("tests/remote_config/rc_expected_requests_live_debugging.json", "r", encoding="utf-8") as f:
            expected_requests = json.load(f)

        payloads = []
        version = 1
        for probe_set in probe_sets:
            payloads.append(remote_config.build_debugger_command(probe_set, version))
            version += 1

        remote_config.send_sequential_commands(payloads, expected_requests=expected_requests)

    def test_tracer_update_sequence(self):
        """Test update sequence, based on a scenario mocked in the proxy"""

        # Index the request number by runtime ID so that we can support applications
        # that spawns multiple worker processes, each running its own RCM client.
        request_number: dict = defaultdict(int)

        with open("tests/remote_config/rc_expected_requests_live_debugging.json", encoding="utf-8") as f:
            live_debugging_expected_requests = json.load(f)

        self.assert_client_fields()

        def validate(data: dict) -> bool:
            """Helper to validate config request content"""

            if not self.response_has_been_overwritten(data):
                return False

            runtime_id = data["request"]["content"]["client"]["client_tracer"]["runtime_id"]
            logger.info(f"validating request number {request_number[runtime_id]}")
            rc_check_request(data, live_debugging_expected_requests[request_number[runtime_id]], caching=True)

            request_number[runtime_id] += 1

            return request_number[runtime_id] >= len(live_debugging_expected_requests)

        interfaces.library.validate_one_remote_configuration(validator=validate)


@rfc("https://docs.google.com/document/d/1u_G7TOr8wJX0dOM_zUDKuRJgxoJU_hVTd5SeaMucQUs/edit#heading=h.octuyiil30ph")
@scenarios.remote_config_mocked_backend_asm_dd
@features.remote_config_object_supported
class Test_RemoteConfigurationUpdateSequenceASMDD(RemoteConfigurationFieldsBasicTests):
    """Tests that over a sequence of related updates, tracers follow the RFC for the ASM DD product"""

    request_number = 0

    def setup_tracer_update_sequence(self):
        with open("tests/remote_config/rc_mocked_responses_asm_dd.json", "r", encoding="utf-8") as f:
            payloads = json.load(f)

        with open("tests/remote_config/rc_expected_requests_asm_dd.json", "r", encoding="utf-8") as f:
            expected_requests = json.load(f)

        remote_config.send_sequential_commands(payloads, expected_requests=expected_requests)

    @irrelevant(
        context.library >= "java@1.4.0" and context.appsec_rules_file is not None,
        reason="ASM_DD not subscribed with custom rules. This is the compliant behavior",
    )
    def test_tracer_update_sequence(self):
        """Test update sequence, based on a scenario mocked in the proxy"""

        self.assert_client_fields()

        with open("tests/remote_config/rc_expected_requests_asm_dd.json", encoding="utf-8") as f:
            asm_dd_expected_requests = json.load(f)

        def validate(data: dict) -> bool:
            """Helper to validate config request content"""

            if not self.response_has_been_overwritten(data):
                return False

            logger.info(f"Validating request #{self.request_number} in {data['log_filename']}")
            rc_check_request(data, asm_dd_expected_requests[self.request_number], caching=True)

            self.request_number += 1

            return self.request_number >= len(asm_dd_expected_requests)

        interfaces.library.validate_one_remote_configuration(validator=validate)


@rfc("https://docs.google.com/document/d/1u_G7TOr8wJX0dOM_zUDKuRJgxoJU_hVTd5SeaMucQUs/edit#heading=h.octuyiil30ph")
@scenarios.remote_config_mocked_backend_asm_features_nocache
@features.appsec_onboarding
class Test_RemoteConfigurationUpdateSequenceFeaturesNoCache(RemoteConfigurationFieldsBasicTests):
    """Tests that over a sequence of related updates, tracers follow the RFC for the Features product
    This test is not relevant for all tracers but C++ and ruby (missing feature). It may be never used
    if those languages directly implements  cache feature.

    It may be brokken as it's using the new RC API, and thus may have a additional
    RC request between each payload. But we do not have a way to check that.
    """

    request_number = 0

    def setup_tracer_update_sequence(self):
        with open("tests/remote_config/rc_mocked_responses_asm_features_nocache.json", "r", encoding="utf-8") as f:
            payloads = json.load(f)

        with open("tests/remote_config/rc_expected_requests_asm_features.json", "r", encoding="utf-8") as f:
            expected_requests = json.load(f)

        remote_config.send_sequential_commands(payloads, expected_requests=expected_requests)

    def test_tracer_update_sequence(self):
        """Test update sequence, based on a scenario mocked in the proxy"""

        with open("tests/remote_config/rc_expected_requests_asm_features.json", encoding="utf-8") as f:
            asm_features_expected_requests = json.load(f)

        self.assert_client_fields()
        previous_products: set[str] | None = None

        def validate(data: dict) -> bool:
            """Helper to validate config request content"""
            nonlocal previous_products

            if not self.response_has_been_overwritten(data):
                return False

            logger.info(f"validating request number {self.request_number}")
            rc_check_request(
                data,
                asm_features_expected_requests[self.request_number],
                caching=False,
                previous_products=previous_products,
            )
            previous_products = set(data["request"]["content"]["client"].get("products", []))

            self.request_number += 1

            return self.request_number >= len(asm_features_expected_requests)

        interfaces.library.validate_one_remote_configuration(validator=validate)


@rfc("https://docs.google.com/document/d/1u_G7TOr8wJX0dOM_zUDKuRJgxoJU_hVTd5SeaMucQUs/edit#heading=h.octuyiil30ph")
@scenarios.appsec_api_security_rc
@features.remote_config_object_supported
class Test_RemoteConfigurationUpdateSequenceASMDDNoCache(RemoteConfigurationFieldsBasicTests):
    """Tests that over a sequence of related updates, tracers follow the RFC for the ASM DD product

    It may be brokken as it's using the new RC API, and thus may have a additional
    RC request between each payload. But we do not have a way to check that.
    """

    request_number = 0

    def setup_tracer_update_sequence(self):
        with open("tests/remote_config/rc_mocked_responses_asm_dd_nocache.json", "r", encoding="utf-8") as f:
            payloads = json.load(f)

        with open("tests/remote_config/rc_expected_requests_asm_dd.json", "r", encoding="utf-8") as f:
            expected_requests = json.load(f)

        remote_config.send_sequential_commands(payloads, expected_requests=expected_requests)

    def test_tracer_update_sequence(self):
        """Test update sequence, based on a scenario mocked in the proxy"""

        self.assert_client_fields()

        with open("tests/remote_config/rc_expected_requests_asm_dd.json", encoding="utf-8") as f:
            asm_dd_expected_requests = json.load(f)

        def validate(data: dict) -> bool:
            """Helper to validate config request content"""

            if not self.response_has_been_overwritten(data):
                return False

            logger.info(f"validating request number {self.request_number}")
            rc_check_request(data, asm_dd_expected_requests[self.request_number], caching=False)

            self.request_number += 1

            return self.request_number >= len(asm_dd_expected_requests)

        interfaces.library.validate_one_remote_configuration(validator=validate)


# XXX: This test can run in any scenario with rc_api_enabled=True. Default will not work, as /v0.7/config is not reported by the agent,
# which will make some tracers (e.g. Ruby) not use RC.
@scenarios.appsec_api_security_rc
@features.remote_config_semantic_versioning
class Test_RemoteConfigurationSemVer:
    """Tests that semantic versioning is reported in remote config"""

    def test_semantic_versioning(self):
        """Test semantic versioning is reported in remote config"""
        messages = list(interfaces.library.get_data(path_filters=r"/v\d+.\d+/config"))
        assert messages, "No remote config messages found"
        logger.info(f"Found {len(messages)} remote config messages")
        for message in messages:
            content = message["request"]["content"]
            client = content.get("client")
            assert client, "Client is required"
            client_tracer = client.get("client_tracer")
            assert client_tracer, "Client tracer is required"
            tracer_version: str = client_tracer.get("tracer_version")
            assert tracer_version, "Tracer version is required"
            # A v prefix is not strictly semver, but it is accepted by our RC backend.
            # dd-trace-go uses this.
            tracer_version = tracer_version.removeprefix("v")
            # This will raise ValueError if the version is invalid semver
            # See: https://pypi.org/project/semantic-version/
            semantic_version.Version(tracer_version)
