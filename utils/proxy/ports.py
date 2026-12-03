from enum import IntEnum


class ProxyPorts(IntEnum):
    """Proxy port are used by the proxy to determine the provenance of the request.

    Where each port forwards to is defined in utils/proxy/routes.py.
    """

    proxy_commands = 11111
    """ Used to change proxy state (mostly what controls mocked responses)"""

    weblog = 8126
    otel_collector = 8128
    dogstatsd_weblog = 8125

    # OTLP exporters: one port per destination, as each exporter is configured with its own endpoint in production
    otlp_agent = 8127
    """The agent's OTLP intake"""
    otlp_collector = 8129
    """The OTel collector"""
    otlp_intake_traces = 8130
    """The backend's OTLP trace intake"""
    otlp_intake_metrics = 8131
    """The backend's OTLP metric intake"""
    otlp_intake_logs = 8132
    """The backend's OTLP log intake"""

    python_buddy = 9001
    nodejs_buddy = 9002
    java_buddy = 9003
    ruby_buddy = 9004
    golang_buddy = 9005
