from utils import context, features, interfaces, scenarios


@features.not_reported
@scenarios.otel_collector
class Test_RunnerIsolation:
    """Nothing from the machine running the tests reaches what the collector sends: the results are the same on any
    machine
    """

    def test_series_host(self) -> None:
        """The exporter uses its fixed hostname, it doesn't detect the one of the machine running the tests"""
        api_key: str = context.scenario.collector_api_key  # type: ignore[attr-defined]
        expected_hostname: str = context.scenario.collector_hostname  # type: ignore[attr-defined]

        hosts: set[str] = set()
        for data in interfaces.mocked_backend.get_data("/api/v2/series", with_api_key=api_key):
            for serie in data["request"]["content"]["series"]:
                # a host resource without name tells no host (e.g. the exporter's own heartbeat, on some versions)
                hosts.update(
                    resource["name"]
                    for resource in serie.get("resources") or []
                    if resource["type"] == "host" and resource.get("name")
                )

        assert hosts == {expected_hostname}

    def test_no_host_metadata(self) -> None:
        """The host metadata describes the machine running the tests: it is not sent"""
        requests = [data["log_filename"] for data in interfaces.mocked_backend.get_data(r"/intake(/.*)?")]

        assert requests == [], f"Host metadata sent: {requests}"
