# The agent image with Agent Data Plane (ADP) in it. AgentContainer builds it and sets both arguments, see
# ADP_IMAGE in utils/_context/containers.py.
# AGENT_IMAGE: the agent image that system-tests runs without ADP.
# ADP_IMAGE: the ADP image to copy ADP from.
ARG AGENT_IMAGE
ARG ADP_IMAGE

FROM ${ADP_IMAGE} AS adp

FROM ${AGENT_IMAGE}

COPY --from=adp /usr/local/bin/agent-data-plane /opt/datadog-agent/embedded/bin/agent-data-plane
COPY --from=adp /opt/datadog/agent-data-plane /opt/datadog/agent-data-plane

# The s6 service that starts the trace-agent. It replaces the one of the agent image.
COPY trace-run /etc/services.d/trace/run
