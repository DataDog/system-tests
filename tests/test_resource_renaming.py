from utils import scenarios, weblog, interfaces, features
from utils._weblog import HttpResponse


def get_endpoint_tag(response: HttpResponse) -> str | None:
    spans = interfaces.library.get_spans(response)
    for _, _, span in spans:
        if "http.endpoint" in span.get("meta", {}):
            return span["meta"]["http.endpoint"]
    return None


def get_agent_endpoint_tag(response: HttpResponse) -> str | None:
    for _, span in interfaces.mocked_backend.get_spans(response):
        endpoint = span.get_tag("http.endpoint")
        if endpoint is not None:
            return endpoint
    return None


@features.resource_renaming
@scenarios.tracing_config_nondefault_3
@scenarios.appsec_blocking
class Test_Resource_Renaming_HTTP_Endpoint_Tag:
    """Test the correct extraction of the http.endpoint tag"""

    def setup_http_endpoint_basic(self):
        """Setup basic endpoint extraction tests"""
        self.r_basic = weblog.get("/resource_renaming/some/url")
        self.r_param_int = weblog.get("/resource_renaming/int/123")
        self.r_param_int_id = weblog.get("/resource_renaming/int_id/123-456.678")
        self.r_param_hex = weblog.get("/resource_renaming/hex/abc123")
        self.r_param_hex_id = weblog.get("/resource_renaming/hex_id/abc123-abc123")
        self.r_param_str = weblog.get("/resource_renaming/files/very-long-filename-with-special-chars")
        self.r_param_str_2 = weblog.get("/resource_renaming/files/test%40%2B%3D")

    def test_http_endpoint_basic(self):
        """Test basic endpoint extraction without parameters"""
        expected = [
            (self.r_basic, "/resource_renaming/some/url"),
            (self.r_param_int, "/resource_renaming/int/{param:int}"),
            (self.r_param_int_id, "/resource_renaming/int_id/{param:int_id}"),
            (self.r_param_hex, "/resource_renaming/hex/{param:hex}"),
            (self.r_param_hex_id, "/resource_renaming/hex_id/{param:hex_id}"),
            (self.r_param_str, "/resource_renaming/files/{param:str}"),
            (self.r_param_str_2, "/resource_renaming/files/{param:str}"),
        ]
        forwarded_count = 0
        for response, endpoint in expected:
            assert get_endpoint_tag(response) == endpoint
            if list(interfaces.mocked_backend.get_traces(response)):
                forwarded_count += 1
                assert get_agent_endpoint_tag(response) == endpoint
        assert forwarded_count > 0, "Expected at least one resource-renaming trace to reach mocked_backend"

    def setup_http_endpoint_root(self):
        """Setup requests for root endpoint testing"""
        self.r_root = weblog.get("/")

    def test_http_endpoint_root(self):
        """Test that root endpoint is handled correctly"""
        assert get_endpoint_tag(self.r_root) == "/"
        if list(interfaces.mocked_backend.get_traces(self.r_root)):
            assert get_agent_endpoint_tag(self.r_root) == "/"

    def setup_http_endpoint_edge_cases(self):
        """Setup requests for edge case testing"""
        self.r_long_path = weblog.get("/resource_renaming/a/b/c/d/e/f/g/h/i/j/k/l/m")
        self.r_empty_segments = weblog.get("/resource_renaming//double//slash")

    def test_http_endpoint_edge_cases(self):
        """Test that edge cases are handled correctly"""
        expected = [
            (self.r_long_path, "/resource_renaming/a/b/c/d/e/f/g"),
            (self.r_empty_segments, "/resource_renaming/double/slash"),
        ]
        forwarded_count = 0
        for response, endpoint in expected:
            assert get_endpoint_tag(response) == endpoint
            if list(interfaces.mocked_backend.get_traces(response)):
                forwarded_count += 1
                assert get_agent_endpoint_tag(response) == endpoint
        assert forwarded_count > 0, "Expected at least one edge-case trace to reach mocked_backend"


@features.resource_renaming
@scenarios.tracing_config_nondefault_3
@scenarios.appsec_blocking
class Test_Resource_Renaming_Stats_Aggregation_Keys:
    """Test that stats aggregation includes method and endpoint in aggregation keys"""

    EXPECTED_HITS: dict[tuple[str, str], int] = {
        ("GET", "/resource_renaming/api/users/{param:int}"): 5,
        ("GET", "/resource_renaming/api/posts/{param:int}"): 3,
    }

    def setup_stats_aggregation_with_method_and_endpoint(self):
        """Generate multiple requests to create stats"""
        # Generate multiple requests to the same endpoint for aggregation
        self.requests = []
        for _ in range(5):
            self.requests.append(weblog.get("/resource_renaming/api/users/123"))
        for _ in range(3):
            self.requests.append(weblog.get("/resource_renaming/api/posts/456"))

        seen_files: set[str] = set()
        observed_hits: dict[tuple[str, str], int] = {}

        def has_expected_stats(data: dict) -> bool:
            if data.get("path") != "/v0.6/stats":
                return False
            log_filename = data.get("log_filename", "")
            if log_filename and log_filename in seen_files:
                return False
            if log_filename:
                seen_files.add(log_filename)
            for stat_bucket in data.get("request", {}).get("content", {}).get("Stats", []):
                for point in stat_bucket.get("Stats", []):
                    key = (point.get("HTTPMethod", ""), point.get("HTTPEndpoint", ""))
                    if key in self.EXPECTED_HITS:
                        observed_hits[key] = observed_hits.get(key, 0) + point.get("TopLevelHits", 0)
            return all(
                observed_hits.get(key, 0) >= expected_count for key, expected_count in self.EXPECTED_HITS.items()
            )

        interfaces.library.wait_for(has_expected_stats, timeout=30)

    def test_stats_aggregation_with_method_and_endpoint(self):
        """Test that stats are aggregated by method and endpoint"""
        stats_points = []
        for stats_data in interfaces.library.get_data("/v0.6/stats"):
            stats = stats_data.get("request", {}).get("content", {}).get("Stats", [])
            for stat_bucket in stats:
                stats_points.extend(stat_bucket.get("Stats", []))

        # Expected hits based on setup method
        expected_hits = self.EXPECTED_HITS

        # Collect actual hits from stats points
        actual_hits: dict[tuple[str, str], int] = {}
        for point in stats_points:
            method = point.get("HTTPMethod", "")
            endpoint = point.get("HTTPEndpoint", "")
            hits = point.get("TopLevelHits", 0)

            if (method, endpoint) in expected_hits:
                actual_hits[(method, endpoint)] = actual_hits.get((method, endpoint), 0) + hits

        # Verify that the hits match expectations
        for (method, endpoint), expected_count in expected_hits.items():
            assert (method, endpoint) in actual_hits, f"Missing stats for {method} {endpoint}"
            actual_count = actual_hits[(method, endpoint)]
            assert actual_count == expected_count, (
                f"Expected {expected_count} hits for {method} {endpoint}, got {actual_count}"
            )

        actual_agent_hits: dict[tuple[str, str], int] = {}
        for point in interfaces.mocked_backend.get_stats():
            method = point.get("HTTPMethod", "")
            endpoint = point.get("HTTPEndpoint", "")
            hits = point.get("TopLevelHits", 0)

            if (method, endpoint) in expected_hits:
                actual_agent_hits[(method, endpoint)] = actual_agent_hits.get((method, endpoint), 0) + hits

        for (method, endpoint), expected_count in expected_hits.items():
            assert (method, endpoint) in actual_agent_hits, (
                f"Missing trace-agent stats in mocked_backend for {method} {endpoint}"
            )
            actual_count = actual_agent_hits[(method, endpoint)]
            assert actual_count == expected_count, (
                f"Expected {expected_count} mocked_backend hits for {method} {endpoint}, got {actual_count}"
            )
