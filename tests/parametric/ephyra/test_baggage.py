"""Ephyra property baggage.

A well-formed inbound baggage header decodes to the same map as the outbound header and as the baggage
the tracer exposes (W3C Baggage).

case {"trace_id", "parent_id", "items": [[key, value], ...]} (raw values, percent-encoded here)
"""

from functools import partial
import urllib.parse

from tests.parametric.conftest import APMLibrary
from tests.parametric.ephyra.utils import Discard, Failure, library_env, run_property
from utils import features, pytest, scenarios


# W3C Baggage: baggage-octet, everything else (and "%") is percent-encoded
BAGGAGE_SAFE = "".join(chr(c) for c in range(0x21, 0x7F) if chr(c) not in '",;\\%')


def baggage_decode(header: str) -> dict[str, str]:
    items = {}
    for member in header.split(","):
        key, _, value = member.split(";")[0].partition("=")
        items[urllib.parse.unquote(key.strip(), errors="replace")] = urllib.parse.unquote(
            value.strip(), errors="replace"
        )
    return items


def check_baggage(test_library: APMLibrary, case: dict) -> None:
    items = {key: value for key, value in case["items"]}
    if len(items) != len(case["items"]):
        raise Discard("duplicate keys")
    inbound = ",".join(f"{key}={urllib.parse.quote(value, safe=BAGGAGE_SAFE)}" for key, value in items.items())
    headers = [
        ("x-datadog-trace-id", str(case["trace_id"])),
        ("x-datadog-parent-id", str(case["parent_id"])),
        ("x-datadog-sampling-priority", "1"),
        ("baggage", inbound),
    ]

    with test_library.dd_extract_headers_and_make_child_span("ephyra", headers) as span:
        exposed = span.get_all_baggage()
        outbound = {k.lower(): v for k, v in test_library.dd_inject_headers(span.span_id)}

    context = f"items {items!r}, inbound baggage {inbound!r}, outbound {outbound.get('baggage')!r}"
    if exposed != items:
        raise Failure("exposed baggage differs", f"exposed {exposed!r}, {context}")
    if "baggage" not in outbound:
        raise Failure("no outbound baggage", context)
    if baggage_decode(outbound["baggage"]) != items:
        raise Failure(
            "outbound baggage decodes differently", f"decoded {baggage_decode(outbound['baggage'])!r}, {context}"
        )


@features.not_reported
@scenarios.parametric
class Test_Ephyra_Baggage:
    @features.datadog_baggage_headers
    @pytest.mark.parametrize("library_env", [library_env({})])
    def test_baggage(self, test_library: APMLibrary) -> None:
        run_property("baggage", test_library, partial(check_baggage, test_library))
