from tests.integration_frameworks.llm.utils import LlmObsSpanEvent
from utils import irrelevant, context


@irrelevant("litellm" not in context.weblog_variant)
class BaseLitellmTest: ...


def span_kind(span_event: LlmObsSpanEvent) -> str | None:
    meta = span_event["meta"]
    return meta.get("span.kind") or meta.get("span", {}).get("kind")


def gateway(span_event: LlmObsSpanEvent) -> str | None:
    metadata_dd = (span_event["meta"].get("metadata") or {}).get("_dd")
    return metadata_dd.get("gateway") if isinstance(metadata_dd, dict) else None


def assert_gateway_marker(span_events: list[LlmObsSpanEvent], expected: str | None) -> None:
    """Only the llm span has the gateway marker, and no span event has a tag about the gateway."""
    for span_event in span_events:
        expected_gateway = expected if span_kind(span_event) == "llm" else None
        assert gateway(span_event) == expected_gateway, (
            f"Span event '{span_event['name']}' of kind '{span_kind(span_event)}' has gateway "
            f"'{gateway(span_event)}', expected '{expected_gateway}'"
        )
        gateway_tags = [tag for tag in span_event["tags"] if "gateway" in tag]
        assert not gateway_tags, f"Span event '{span_event['name']}' has gateway tags {gateway_tags}"
