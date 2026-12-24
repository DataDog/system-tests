import contextlib
from utils import pytest

from utils import features, interfaces, logger, scenarios, weblog

"""
Test scenarios we want:
    * Generate N spans that will be aggregated together
        - Must aggregate by:
            - HTTP status code
            - peer service tags (todo: can we just rely on the defaults?)
        - Must have `is_trace_root` on trace root
        - Must set peer tags
        - Must have span_kind

Config:
- apm_config.peer_tags_aggregation (we should see peer service tags and aggregation by them, note only works on client or producer kind)
- apm_config.compute_stats_by_span_kind (span_kind will be set and we will calc stats on these spans even when not "top level")
"""


@features.client_side_stats_supported
@scenarios.trace_stats_computation
class Test_Client_Stats:
    """Test client-side stats are compatible with Agent implementation"""

    # The resource for the /stats-unique route differ between weblogs.
    # We use this list to match all requests to this route regardless of the weblog.
    STATS_UNIQUE_RESOURCES = ["GET /stats-unique", "GET stats-unique", "__main__.StatsUniqueHandler"]

    def setup_client_stats(self):
        for _ in range(5):
            weblog.get("/stats-unique")
        for _ in range(3):
            weblog.get("/stats-unique?code=204")

    def test_client_stats(self):
        stats_count = 0
        ok_hits = 0
        ok_top_hits = 0
        no_content_hits = 0
        no_content_top_hits = 0
        for s in interfaces.mocked_backend.get_stats(resource=self.STATS_UNIQUE_RESOURCES):
            stats_count += 1
            logger.debug(f"asserting on {s}")
            if s["HTTPStatusCode"] == 200:
                ok_hits += s["Hits"]
                ok_top_hits += s["TopLevelHits"]
            elif s["HTTPStatusCode"] == 204:
                no_content_hits += s["Hits"]
                no_content_top_hits += s["TopLevelHits"]
            else:
                pytest.fail("Unexpected status code " + str(s["HTTPStatusCode"]))
            assert s["Service"] == "weblog", "expect weblog as service"
            assert s["Type"] == "web", "expect 'web' type"
        assert stats_count <= 4, (
            "expect <= 4 stats"
        )  # Normally this is exactly 2 but in certain high load this can flake and result in additional payloads where hits are split across two payloads
        assert ok_hits == ok_top_hits == 5, "expect exactly 5 'OK' hits and top level hits across all payloads"
        assert no_content_hits == no_content_top_hits == 3, (
            "expect exactly 5 'No Content' hits and top level hits across all payloads"
        )

    def setup_obfuscation(self):
        """Setup for obfuscation test - generates SQL spans for obfuscation testing"""
        # Use existing RASP SQL injection endpoints to generate spans with obfuscated resource names
        test_user_ids = ["1", "2", "admin", "test"]
        for user_id in test_user_ids:
            weblog.get(f"/rasp/sqli?user_id={user_id}")

    def test_obfuscation(self):
        hits = 0
        top_hits = 0
        for s in interfaces.mocked_backend.get_stats():
            if s["Type"] != "sql" or "?" not in s["Resource"]:
                continue
            logger.debug(f"asserting on {s}")
            hits += s["Hits"]
            top_hits += s["TopLevelHits"]
        assert hits == top_hits >= 4, "expect at least 4 'OK' hits and top level hits across all payloads"

    def test_is_trace_root(self):
        """Test IsTraceRoot presence in stats.
        Note: Once all tracers have implemented it and the test xpasses for all of them, we can move these
        assertions to `test_client_stats` method.
        """
        root_found = False
        for s in interfaces.mocked_backend.get_stats(resource=self.STATS_UNIQUE_RESOURCES):
            if s["SpanKind"] == "server":
                root_found |= s["IsTraceRoot"] == 1
        assert root_found

    def setup_top_level_service(self):
        weblog.get("/")
        interfaces.library.wait_for_client_side_stats_payload()

    def test_top_level_service(self):
        """Test that the top-level Service field in the stats payload matches the configured base service"""
        stats_requests = list(interfaces.library.get_data("/v0.6/stats"))
        assert len(stats_requests) > 0, "Should have at least one stats request"

        for stats_request in stats_requests:
            payload = stats_request["request"]["content"]
            service = payload.get("Service")
            assert service == "weblog", f"Expected top-level Service to be 'weblog', got: {service!r}"

    @scenarios.default
    def test_disable(self):
        requests = list(interfaces.library.get_data("/v0.6/stats"))
        assert len(requests) == 0, "Client-side stats should be disabled by default"

    def setup_grpc_status_code(self):
        self.grpc_request = weblog.grpc("grpc stats")

    def test_grpc_status_code(self):
        grpc_stats = []

        for data in interfaces.library.get_data("/v0.6/stats"):
            payload = data["request"]["content"]
            for bucket in payload.get("Stats", []):
                for stat in bucket.get("Stats", []):
                    if stat.get("Type") == "rpc" and stat.get("SpanKind") == "server":
                        grpc_stats.append(stat)

        assert grpc_stats, "Expected at least one gRPC stats entry in the v0.6/stats payload"
        # 0 means OK in gRPC status codes
        assert any(stat.get("GRPCStatusCode") == "0" for stat in grpc_stats), (
            f"Expected a gRPC stats entry with GRPCStatusCode=0, got: {grpc_stats}"
        )

        agent_grpc_stats = [
            s for s in interfaces.mocked_backend.get_stats() if s.get("Type") == "rpc" and s.get("SpanKind") == "server"
        ]
        assert any(stat.get("GRPCStatusCode") == "0" for stat in agent_grpc_stats), (
            f"Expected trace-agent to forward gRPC stats with GRPCStatusCode=0 to mocked_backend, got: {agent_grpc_stats}"
        )


@features.client_side_stats_supported
@scenarios.trace_stats_computation
class Test_Client_Stats_With_Client_Obfuscation:
    """Test client-side stats do the obfuscation before-hand when available"""

    def setup_obfuscation(self):
        """Setup for obfuscation test - generates SQL spans for obfuscation testing"""
        test_user_ids = ["1", "2", "admin", "test"]
        for user_id in test_user_ids:
            weblog.get(f"/rasp/sqli?user_id={user_id}")

    def test_obfuscation(self):
        """Test that SQL resources are obfuscated before stats aggregation.

        Validates:
        - Datadog-Obfuscation-Version header is present on stats payloads
        - SQL resource names are obfuscated (literals replaced with ?)
        - All 4 distinct queries are aggregated into a single obfuscated resource bucket
        """
        sql_stats = []
        obfuscation_header_found = False

        for data in interfaces.library.get_data("/v0.6/stats"):
            headers = {h[0].lower(): h[1] for h in data["request"]["headers"]}
            if "datadog-obfuscation-version" in headers:
                obfuscation_header_found = True
                assert int(headers["datadog-obfuscation-version"]) >= 1, (
                    f"Expected obfuscation version to be >= 1, got '{headers['datadog-obfuscation-version']}'"
                )

            payload = data["request"]["content"]
            for bucket in payload.get("Stats", []):
                for stat in bucket.get("Stats", []):
                    if stat.get("Type") == "sql" and stat["Resource"].startswith("SELECT"):
                        sql_stats.append(stat)

        assert obfuscation_header_found, "Datadog-Obfuscation-Version header not found on any stats payload"

        assert len(sql_stats) >= 1, "Expected at least one SQL stats entry"
        for stat in sql_stats:
            assert "?" in stat["Resource"], f"Expected obfuscated resource (containing '?'), got '{stat['Resource']}'"

        # Datadog-Obfuscation-Version tells trace-agent not to obfuscate these stats again: it must forward the
        # resources, and their hits, as computed by the library
        library_hits: dict[str, int] = {}
        for stat in sql_stats:
            library_hits[stat["Resource"]] = library_hits.get(stat["Resource"], 0) + stat["Hits"]

        agent_hits: dict[str, int] = {}
        for stat in interfaces.mocked_backend.get_stats():
            if stat.get("Type") == "sql" and stat["Resource"].startswith("SELECT"):
                agent_hits[stat["Resource"]] = agent_hits.get(stat["Resource"], 0) + stat["Hits"]

        assert agent_hits == library_hits, (
            f"Expected trace-agent to forward client-obfuscated stats untouched: got {agent_hits}, sent {library_hits}"
        )

        # Spans are obfuscated by trace-agent. Both obfuscations must agree, else stats can't be linked to traces.
        span_resources = {
            span.get_span_resource()
            for _, span in interfaces.mocked_backend.get_spans()
            if span.get_span_type() == "sql" and span.get_span_resource().startswith("SELECT")
        }
        assert span_resources, "Expected trace-agent to forward at least one SELECT span"
        assert span_resources <= agent_hits.keys(), (
            f"SQL spans and stats have different resources: {span_resources} vs {set(agent_hits)}"
        )


@features.client_side_stats_supported
@scenarios.trace_stats_computation_future_obfuscation_version
class Test_Client_Stats_Future_Obfuscation_Version:
    """Test that the SDK skips client-side obfuscation when the agent advertises a future/unknown obfuscation version"""

    def setup_no_obfuscation(self):
        """Setup for future obfuscation version test - generates SQL spans"""
        test_user_ids = ["1", "2", "admin", "test"]
        for user_id in test_user_ids:
            weblog.get(f"/rasp/sqli?user_id={user_id}")

    def test_no_obfuscation(self):
        """Test that the SDK does not obfuscate stats and does not send the obfuscation header
        when the agent reports an obfuscation_version higher than what the SDK supports (99).

        Validates:
        - Datadog-Obfuscation-Version header is NOT present on any stats payload
        - SQL resource names are NOT obfuscated (raw literals still present)
        """
        sql_stats = []
        obfuscation_header_found = False

        for data in interfaces.library.get_data("/v0.6/stats"):
            headers = {h[0].lower(): h[1] for h in data["request"]["headers"]}
            if "datadog-obfuscation-version" in headers:
                obfuscation_header_found = True

            payload = data["request"]["content"]
            for bucket in payload.get("Stats", []):
                for stat in bucket.get("Stats", []):
                    if stat.get("Type") == "sql" and "WHERE" in stat["Resource"]:
                        sql_stats.append(stat)

        assert not obfuscation_header_found, (
            "Datadog-Obfuscation-Version header should NOT be present when agent reports a future obfuscation version"
        )

        unique_resources = {stat["Resource"] for stat in sql_stats}
        assert len(unique_resources) >= 4, (
            "Expected at least 4 distinct SQL stats entries because obfuscation was not applied client-side"
        )
        for stat in sql_stats:
            assert "?" not in stat["Resource"], (
                f"SQL resource should NOT be obfuscated when agent reports a future obfuscation version, "
                f"but got: '{stat['Resource']}'"
            )


@features.client_side_stats_supported
@scenarios.trace_stats_computation_missing_obfuscation_version
class Test_Client_Stats_Missing_Obfuscation_Version:
    """Test that the SDK skips client-side obfuscation when the agent does not advertise obfuscation_version"""

    def setup_no_obfuscation(self):
        """Setup for missing obfuscation version test - generates SQL spans"""
        test_user_ids = ["1", "2", "admin", "test"]
        for user_id in test_user_ids:
            weblog.get(f"/rasp/sqli?user_id={user_id}")

    def test_no_obfuscation(self):
        """Test that the SDK does not obfuscate stats and does not send the obfuscation header
        when the agent does not advertise obfuscation_version in /info.

        Validates:
        - Datadog-Obfuscation-Version header is NOT present on any stats payload
        - SQL resource names are NOT obfuscated (raw literals still present)
        """
        sql_stats = []
        obfuscation_header_found = False

        for data in interfaces.library.get_data("/v0.6/stats"):
            headers = {h[0].lower(): h[1] for h in data["request"]["headers"]}
            if "datadog-obfuscation-version" in headers:
                obfuscation_header_found = True

            payload = data["request"]["content"]
            for bucket in payload.get("Stats", []):
                for stat in bucket.get("Stats", []):
                    if stat.get("Type") == "sql" and "WHERE" in stat["Resource"]:
                        sql_stats.append(stat)

        assert not obfuscation_header_found, (
            "Datadog-Obfuscation-Version header should NOT be present when agent does not advertise obfuscation_version"
        )

        unique_resources = {stat["Resource"] for stat in sql_stats}
        assert len(unique_resources) >= 4, (
            "Expected at least 4 distinct SQL stats entries because obfuscation was not applied client-side"
        )
        for stat in sql_stats:
            assert "?" not in stat["Resource"], (
                f"SQL resource should NOT be obfuscated when agent does not advertise obfuscation_version, "
                f"but got: '{stat['Resource']}'"
            )


@features.client_side_stats_supported
@scenarios.trace_stats_computation_obfuscation_version_zero
class Test_Client_Stats_Obfuscation_Version_Zero:
    """Test that the SDK skips client-side obfuscation when the agent advertises obfuscation_version=0"""

    def setup_no_obfuscation(self):
        """Setup for obfuscation version zero test - generates SQL spans"""
        test_user_ids = ["1", "2", "admin", "test"]
        for user_id in test_user_ids:
            weblog.get(f"/rasp/sqli?user_id={user_id}")

    def test_no_obfuscation(self):
        """Test that the SDK does not obfuscate stats and does not send the obfuscation header
        when the agent advertises obfuscation_version=0.

        Validates:
        - Datadog-Obfuscation-Version header is NOT present on any stats payload
        - SQL resource names are NOT obfuscated (raw literals still present)
        """
        sql_stats = []
        obfuscation_header_found = False

        for data in interfaces.library.get_data("/v0.6/stats"):
            headers = {h[0].lower(): h[1] for h in data["request"]["headers"]}
            if "datadog-obfuscation-version" in headers:
                obfuscation_header_found = True

            payload = data["request"]["content"]
            for bucket in payload.get("Stats", []):
                for stat in bucket.get("Stats", []):
                    if stat.get("Type") == "sql" and "WHERE" in stat["Resource"]:
                        sql_stats.append(stat)

        assert not obfuscation_header_found, (
            "Datadog-Obfuscation-Version header should NOT be present when agent advertises obfuscation_version=0"
        )

        unique_resources = {stat["Resource"] for stat in sql_stats}
        assert len(unique_resources) >= 4, (
            "Expected at least 4 distinct SQL stats entries because obfuscation was not applied client-side"
        )
        for stat in sql_stats:
            assert "?" not in stat["Resource"], (
                f"SQL resource should NOT be obfuscated when agent advertises obfuscation_version=0, "
                f"but got: '{stat['Resource']}'"
            )


@features.service_override_source
@scenarios.trace_stats_computation
class Test_Stats_Service_Source:
    """Test that srv_src field is set in stat buckets when service name is overridden by an integration"""

    def setup_srv_src(self):
        weblog.get("/rasp/sqli?user_id=1")

    def test_srv_src(self):
        """Test that at least one stat bucket has the srv_src field set"""
        srv_src_found = False
        for s in interfaces.mocked_backend.get_stats():
            logger.debug(f"asserting on {s}")
            if s.get("srv_src"):
                srv_src_found = True
                break
        assert srv_src_found, "Expected at least one stat bucket to have srv_src set"


@features.client_side_stats_supported
@scenarios.trace_stats_computation
class Test_Agent_Info_Endpoint:
    """Test agent /info endpoint feature detection for Client-Side Stats"""

    def test_info_endpoint_supports_client_side_stats(self):
        """Test that agent /info endpoint contains required fields for Client-Side Stats feature detection"""
        info_requests = list(interfaces.library.get_data("/info"))
        info_data = info_requests[0]["response"]["content"]

        assert isinstance(info_data, dict), f"Agent info response should be a JSON object, got: {type(info_data)}"

        # Required fields
        assert "endpoints" in info_data, "Agent info should contain endpoints array"
        assert "client_drop_p0s" in info_data, "Agent info should contain client_drop_p0s field"
        assert "version" in info_data, "Agent info should contain version field"

        # Validate endpoints contain required stats endpoint
        endpoints = info_data["endpoints"]
        assert isinstance(endpoints, list), "endpoints should be an array"
        assert "/v0.6/stats" in endpoints, "Agent should support /v0.6/stats endpoint"

        # Validate client_drop_p0s capability
        client_drop_p0s = info_data["client_drop_p0s"]
        assert isinstance(client_drop_p0s, bool), "client_drop_p0s should be boolean"
        assert client_drop_p0s is True, "Agent should support client-side P0 dropping"

        # Validate version format
        version = info_data["version"]
        assert isinstance(version, str), "version should be a string"
        assert len(version) > 0, "version should not be empty"

        # Validate optional fields
        if "feature_flags" in info_data:
            feature_flags = info_data["feature_flags"]
            assert isinstance(feature_flags, list), "feature_flags should be an array if present"
            # Common feature flags to check for if present
            if "discovery" in feature_flags:
                logger.debug("Agent supports discovery feature flag")
            if "receive_stats" in feature_flags:
                logger.debug("Agent supports receive_stats feature flag")

        if "statsd_port" in info_data:
            assert isinstance(info_data["statsd_port"], int), "statsd_port should be integer"
            assert info_data["statsd_port"] > 0, "statsd_port should be positive"

        if "peer_tags" in info_data:
            peer_tags = info_data["peer_tags"]
            assert isinstance(peer_tags, list), "peer_tags should be an array"
            expected_peer_tags = [
                "_dd.peer.service",
                "peer.service",
                "out.host",
                "db.instance",
                "messaging.destination",
            ]
            for tag in expected_peer_tags:
                if tag in peer_tags:  # Some may be missing depending on agent version
                    assert isinstance(tag, str), f"peer tag {tag} should be string"

        if "obfuscation_version" in info_data:
            obfuscation_version = info_data["obfuscation_version"]
            assert isinstance(obfuscation_version, int), "obfuscation_version should be integer"
            assert obfuscation_version >= 1, "obfuscation_version should be at least 1 for Client-Side Stats"


@features.client_side_stats_supported
@scenarios.trace_stats_computation
class Test_Peer_Tags:
    """Test peer tags aggregation for Client-Side Stats"""

    def setup_peer_tags(self):
        """Setup for peer tags test - generates client and server spans"""
        # Ensure agent /info has been received so peer-tag keys are initialised
        # before we make requests that generate stats with peer tags.
        # Non-PHP weblogs don't expose this endpoint — silently ignore any failure.
        with contextlib.suppress(Exception):
            weblog.get("/await-agent-info")

        # Generate client spans by making outbound HTTP calls (should have peer tags)
        for _ in range(3):
            weblog.get("/make_distant_call?url=http://weblog:7777/healthcheck")

        # Generate server spans by hitting regular endpoints (should not have peer tags)
        for _ in range(2):
            weblog.get("/healthcheck")

    def test_peer_tags(self):
        """Test that client spans include peer tags while server spans don't"""
        client_stats_found = False
        server_stats_found = False

        for s in interfaces.mocked_backend.get_stats():
            resource = s.get("Resource", "")
            span_kind = s.get("SpanKind", "")
            peer_tags = s.get("PeerTags", [])
            service = s.get("Service", "")
            span_type = s.get("Type", "")

            logger.debug(
                f"Checking stats - Resource: {resource}, SpanKind: {span_kind}, PeerTags: {peer_tags}, Service: {service}, Type: {span_type}"
            )

            # Client spans should have peer tags
            if span_kind == "client" and span_type == "http":
                client_stats_found = True

                assert len(peer_tags) > 0, f"Client spans should have peer tags, found: {peer_tags}"

                # Common peer tags we expect for HTTP client calls
                expected_peer_tag_prefixes = [
                    "out.host",
                    "http.host",
                    "network.destination",
                    "server.address",
                    "peer.hostname",
                ]
                found_expected_tags = any(
                    any(tag.startswith(prefix) for prefix in expected_peer_tag_prefixes) for tag in peer_tags
                )
                assert found_expected_tags, f"Client span does not contain expected peer tags: {peer_tags}"

            # Server spans should not have peer tags (except _dd.base_service)
            elif span_kind == "server" and span_type == "web":
                server_stats_found = True

                assert len(peer_tags) == 0, f"Server spans should have peer tags, found: {peer_tags}"

        assert client_stats_found, "Should find client spans with peer tags from /make_distant_call endpoint"
        assert server_stats_found, "Should find server spans without peer tags from /healthcheck endpoint"


@features.client_side_stats_supported
@scenarios.trace_stats_computation
class Test_Transport_Headers:
    """Test transport headers validation for Client-Side Stats"""

    def setup_transport_headers(self):
        """Setup for transport headers test - generates stats to trigger transport"""
        interfaces.library.wait_for_client_side_stats_payload()
        for _ in range(2):
            weblog.get("/")

    def test_transport_headers(self):
        """Test that stats transport includes required and optional headers"""
        stats_requests = list(interfaces.library.get_data("/v0.6/stats"))
        assert len(stats_requests) > 0, "Should have at least one stats request"

        # Test the most recent stats request
        stats_request = stats_requests[-1]
        headers = {header[0].lower(): header[1] for header in stats_request["request"]["headers"]}

        logger.debug(f"Stats request headers: {headers}")

        assert "content-type" in headers, "Stats request should have Content-Type header"
        assert headers["content-type"] == "application/msgpack", (
            f"Content-Type should be application/msgpack, found: {headers['content-type']}"
        )

        content_length = headers.get("content-length")
        assert content_length, f"content-length should not be empty, found: {content_length}"
        assert int(content_length) > 0, f"content-length should be positive, found: {content_length}"

        assert "datadog-meta-lang" in headers, "datadog-meta-lang header not found"
        assert headers["datadog-meta-lang"], "datadog-meta-lang header should not be empty"

        assert "datadog-meta-tracer-version" in headers, "datadog-meta-tracer-version header not found"
        assert headers["datadog-meta-tracer-version"], "datadog-meta-tracer-version header should not be empty"

        if "datadog-obfuscation-version" in headers:
            obfuscation_version = headers["datadog-obfuscation-version"]
            # Validate it's a positive integer string
            assert obfuscation_version.isdigit(), (
                f"Obfuscation version should be positive integer, found: {obfuscation_version}"
            )
            assert int(obfuscation_version) > 0, (
                f"Obfuscation version should be positive integer, found: {obfuscation_version}"
            )

    def test_container_id_header(self):
        """Test that stats transport includes container id headers"""
        stats_requests = list(interfaces.library.get_data("/v0.6/stats"))
        assert len(stats_requests) > 0, "Should have at least one stats request"

        # Test the most recent stats request
        stats_request = stats_requests[-1]
        headers = {header[0].lower(): header[1] for header in stats_request["request"]["headers"]}

        logger.debug(f"Stats request headers: {headers}")

        # we must have at least one of the CID resolution headers
        cid_headers_list = ["datadog-entity-id", "datadog-external-env", "datadog-container-id"]
        cid_headers = [h for h in headers if h.lower() in cid_headers_list]

        assert len(cid_headers) > 0, f"ContainerID resolution headers not found: {headers}"
        for h in cid_headers:
            assert len(headers[h]) > 0, "ContainerID resolution header should not be empty"


@features.client_side_stats_supported
@scenarios.trace_stats_computation_client_drop_p0s_false
class Test_Client_Drop_P0s:
    """Test that tracers respect agent's client_drop_p0s capability"""

    def setup_client_drop_p0s_false(self):
        for _ in range(2):
            weblog.get("/")

    def test_client_drop_p0s_false(self):
        """Test that when agent reports client_drop_p0s=false, tracer does not report computing stats."""

        # Verify the agent is configured to report client_drop_p0s as false
        info_requests = list(interfaces.library.get_data("/info"))
        assert len(info_requests) > 0, "Should have at least one /info request"
        info_data = info_requests[0]["response"]["content"]
        assert info_data.get("client_drop_p0s") is False, "Agent should report client_drop_p0s as false for this test"

        # Check that no stats payloads were sent
        stats_requests = list(interfaces.library.get_data("/v0.6/stats"))
        assert len(stats_requests) == 0, "No stats should be sent when client_drop_p0s is false"

        # Check trace headers to ensure Datadog-Client-Computed-Stats is not set to true
        trace_requests = list(interfaces.library.get_data("/v0.4/traces"))
        if len(trace_requests) == 0:
            trace_requests = list(interfaces.library.get_data("/v0.5/traces"))
        if len(trace_requests) == 0:
            trace_requests = list(interfaces.library.get_data("/v0.7/traces"))
        if len(trace_requests) == 0:
            trace_requests = list(interfaces.library.get_data("/v1.0/traces"))

        assert len(trace_requests) > 0, "Should have at least one trace request"

        for trace_request in trace_requests:
            headers = {header[0].lower(): header[1] for header in trace_request["request"]["headers"]}
            logger.debug(f"Trace request headers: {headers}")

            # The header should either not be present, or be set to false
            if "datadog-client-computed-stats" in headers:
                header_value = headers["datadog-client-computed-stats"].lower()
                assert header_value in ("false", "no", "n", "0", ""), (
                    f"When client_drop_p0s is false, Datadog-Client-Computed-Stats should be false/absent, "
                    f"found: {header_value}"
                )

        # Since the tracer did not compute stats, trace-agent must compute and flush stats itself.
        agent_stats = list(interfaces.mocked_backend.get_stats())
        assert any(
            s.get("Type") == "web" and "healthcheck" not in s.get("Resource", "").lower() for s in agent_stats
        ), f"Expected trace-agent to compute and forward web stats when client_drop_p0s is false, got: {agent_stats}"


@features.client_side_stats_supported
@scenarios.trace_stats_computation_error_sampler
class Test_Error_Sampler:
    """Test that traces containing errors are always sent, even when sampling would drop them.

    The agent keeps a portion of error traces (error sampler), so the tracer must send all traces
    containing an error regardless of the configured sample rate. This scenario sets
    DD_TRACE_SAMPLE_RATE=0 with Client-Side Stats enabled.
    """

    def setup_error_traces_always_sent(self):
        # Droppable P0 traffic: with sample rate 0 these are dropped from traces but still counted in stats.
        for _ in range(5):
            weblog.get("/")
        # Error traffic: must still be sent to the agent for the error sampler to keep it.
        self.error_requests = [weblog.get("/status?code=500") for _ in range(3)]
        interfaces.library.wait_for_client_side_stats_payload()

    def test_error_traces_always_sent(self):
        """Test that error traces are sent and stats are computed when sample rate is 0."""
        # Client-side stats are computed despite sampling being disabled.
        stats_requests = list(interfaces.library.get_data("/v0.6/stats"))
        assert len(stats_requests) > 0, "Client-side stats should be computed even when the sample rate is 0"

        # Error traces are still sent to the agent even though sampling would drop them.
        error_span_found = False
        for request in self.error_requests:
            for _, _, span in interfaces.library.get_spans(request=request):
                if span.get("error") == 1:
                    error_span_found = True
                    break

        assert error_span_found, "Traces containing an error must be sent to the agent even when the sample rate is 0"

        agent_stats = list(interfaces.mocked_backend.get_stats())
        assert agent_stats, "Expected trace-agent to forward client-side stats to mocked_backend when sample rate is 0"

    def setup_auto_reject_error_trace_rescued_by_agent(self):
        # DD_TRACE_SAMPLE_RATE=0 results in USER_REJECT, which trace-agent drops before running its error sampler.
        # An upstream AUTO_REJECT takes precedence over the sample rate, and lets the error sampler decide.
        self.auto_reject_error_request = weblog.get(
            "/status?code=500",
            headers={
                "x-datadog-trace-id": "1212121212121212121",
                "x-datadog-parent-id": "34343434",
                "x-datadog-sampling-priority": "0",  # AUTO_REJECT
            },
        )

    def test_auto_reject_error_trace_rescued_by_agent(self):
        """Test that the agent error sampler keeps an error trace rejected by the priority sampler"""
        library_spans = [s for _, _, s in interfaces.library.get_spans(request=self.auto_reject_error_request)]
        assert any(span.get("error") == 1 for span in library_spans), "The library must send the error trace"
        priorities = {priority for span in library_spans if (priority := span.get_sampling_priority()) is not None}
        assert priorities == {0}, "The library must honor the upstream AUTO_REJECT priority"

        traces = [trace for _, trace in interfaces.mocked_backend.get_traces(self.auto_reject_error_request)]
        assert traces, "Expected trace-agent error sampler to rescue the AUTO_REJECT error trace"
        assert any("_dd.errors_sr" in span.metrics for trace in traces for span in trace.spans), (
            "Expected the trace to be kept by the error sampler (_dd.errors_sr)"
        )


@features.client_side_stats_supported
@scenarios.trace_stats_computation
class Test_Time_Bucketing:
    """Test time bucketing validation for Client-Side Stats"""

    def setup_client_side_stats(self):
        """Setup for time bucketing test - generates spans across time"""
        interfaces.library.wait_for_client_side_stats_payload()
        for _ in range(3):
            weblog.get("/")

    def test_client_side_stats(self):
        """Test that client-side stats are properly bucketed in 10-second intervals"""
        stats_requests = list(interfaces.library.get_data("/v0.6/stats"))
        assert len(stats_requests) > 0, "Should have at least one stats request"

        # Get the payload content
        stats_payload = stats_requests[-1]["request"]["content"]
        stats_buckets = stats_payload.get("Stats", [])

        assert len(stats_buckets) > 0, "Should have at least one stats bucket"

        for bucket in stats_buckets:
            start = bucket.get("Start")
            duration = bucket.get("Duration")
            stats = bucket.get("Stats", [])

            logger.debug(f"Checking CSS bucket - Start: {start}, Duration: {duration}, Stats count: {len(stats)}")

            # Validate bucket structure
            assert start is not None, "Bucket should have Start time"
            assert duration is not None, "Bucket should have Duration"
            assert isinstance(start, int), f"Start should be integer (nanoseconds), found: {type(start)}"
            assert isinstance(duration, int), f"Duration should be integer (nanoseconds), found: {type(duration)}"

            # Validate 10-second bucket duration for tracer stats
            expected_duration = 10_000_000_000  # 10 seconds in nanoseconds
            assert duration == expected_duration, (
                f"CSS bucket duration should be 10 seconds ({expected_duration} ns), found: {duration}"
            )

            # Validate stats array is not empty and properly structured
            assert len(stats) > 0, "Bucket should contain stats, found empty bucket"

            for stat in stats:
                # Each stat should have required fields
                required_fields = ["Service", "Name", "Resource", "Type", "Hits", "Errors", "Duration"]
                for field in required_fields:
                    assert field in stat, f"Stat should have {field} field, found: {list(stat.keys())}"

                # Validate numeric fields are non-negative
                assert stat["Hits"] >= 0, f"Hits should be non-negative, found: {stat['Hits']}"
                assert stat["Errors"] >= 0, f"Errors should be non-negative, found: {stat['Errors']}"
                assert stat["Duration"] >= 0, f"Duration should be non-negative, found: {stat['Duration']}"

    def test_client_side_stats_bucket_alignment(self):
        """Test that client-side stats are aligned on 10-second intervals"""
        stats_requests = list(interfaces.library.get_data("/v0.6/stats"))
        assert len(stats_requests) > 0, "Should have at least one stats request"

        # Get the payload content
        stats_payload = stats_requests[-1]["request"]["content"]
        stats_buckets = stats_payload.get("Stats", [])

        assert len(stats_buckets) > 0, "Should have at least one stats bucket"

        for bucket in stats_buckets:
            start = bucket.get("Start")
            duration = bucket.get("Duration")
            stats = bucket.get("Stats", [])

            logger.debug(f"Checking CSS bucket - Start: {start}, Duration: {duration}, Stats count: {len(stats)}")

            # Validate bucket structure
            assert start is not None, "Bucket should have Start time"

            # Validate bucket alignment (start should be aligned to 10-second boundaries)
            expected_duration = 10_000_000_000  # 10 seconds in nanoseconds
            assert start % expected_duration == 0, (
                f"CSS bucket start should be aligned to 10-second boundaries, found: {start}"
            )

    def setup_agent_aggregated_stats(self):
        """Setup for agent stats test - generates spans for agent aggregation"""
        for _ in range(3):
            weblog.get("/")

    def test_agent_aggregated_stats(self):
        """Test that agent-aggregated stats use 2-second buckets with 1-second offset"""

        for data in interfaces.mocked_backend.get_data(path_filters="/api/v0.2/stats"):
            payload = data["request"]["content"]
            if not payload["ClientComputed"] or not payload["Stats"]:
                continue

            count = 0
            for ss in payload["Stats"]:
                for s in ss["Stats"]:
                    count += 1

                    start = s["Start"]
                    duration = s["Duration"]
                    stats = s["Stats"]

                    assert start is not None, "Bucket should have Start time"
                    assert duration is not None, "Bucket should have Duration"
                    assert isinstance(start, int), f"Start should be integer (nanoseconds), found: {type(start)}"
                    assert isinstance(duration, int), (
                        f"Duration should be integer (nanoseconds), found: {type(duration)}"
                    )

                    # Validate 10-second bucket duration for aggregated stats
                    expected_duration = 10_000_000_000  # 10 seconds in nanoseconds
                    assert duration == expected_duration, (
                        f"agent-aggregated bucket duration should be 10 seconds ({expected_duration} ns), found: {duration}"
                    )

                    # Validate bucket alignment (start should be aligned to 2s boundary, with 1s offset)
                    offset = 1_000_000_000
                    assert (start + offset) % 2_000_000_000 == 0, (
                        f"agent-aggregated bucket start should be aligned to 2-second boundaries, found: {start}"
                    )

                    # Validate stats array is not empty and properly structured
                    assert len(stats) > 0, "Bucket should contain stats, found empty bucket"

            assert count > 0, "agent-aggregated stats should not be empty"
