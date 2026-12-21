"""Ephyra property tracestate.

Other vendors' tracestate members are passed through verbatim after one leading dd member (which may be
dropped when the inbound dd value leaves no room for the last parent id), and the outbound tracestate is
well-formed (W3C Trace Context 3.3).

case {"trace_id", "parent_id", "sampled", "members": [[key, value], ...], "dd": null | {"s", "o", "tags"}, "dd_pos"}
"""

from functools import partial
import re

from tests.parametric.conftest import APMLibrary
from tests.parametric.ephyra.utils import Discard, Failure, library_env, run_property, tracestate_members
from utils import features, pytest, scenarios


# W3C Trace Context 3.3.1.3.1/3.3.1.3.2
TS_KEY = re.compile(r"[a-z][a-z0-9_\-*/]{0,255}|[a-z0-9][a-z0-9_\-*/]{0,240}@[a-z][a-z0-9_\-*/]{0,13}")
TS_VALUE = re.compile(r"[\x20-\x2b\x2d-\x3c\x3e-\x7e]*[\x21-\x2b\x2d-\x3c\x3e-\x7e]")  # length checked apart
TS_MAX_LEN = 512  # vendors may truncate beyond this, keep inbound well below it


def check_tracestate(test_library: APMLibrary, case: dict) -> None:
    foreign = [(key, value) for key, value in case["members"]]
    if len({key for key, _ in foreign}) != len(foreign):
        raise Discard("duplicate foreign keys")
    members = [f"{key}={value}" for key, value in foreign]
    # the inbound dd value plus the last parent id may not fit in 256 chars: dropping the dd member is one way out
    dd_may_drop = False
    if case["dd"] is not None:
        dd = case["dd"]
        fields = ([f"s:{dd['s']}"] if dd["s"] is not None else []) + ([f"o:{dd['o']}"] if dd["o"] else [])
        fields += [f"t.{key}:{value}" for key, value in dd["tags"]]
        dd_value = ";".join(fields)
        if len(dd_value) > 256 or not TS_VALUE.fullmatch(dd_value):
            raise Discard("inbound dd value empty, too long or malformed")
        members.insert(case["dd_pos"] % (len(members) + 1), f"dd={dd_value}")
        dd_may_drop = len(dd_value) + len(";p:") + 16 > 256
    inbound = ",".join(members)
    if len(inbound) > TS_MAX_LEN - 64:
        raise Discard("inbound tracestate close to 512 chars")
    for key, value in foreign:
        if not TS_KEY.fullmatch(key) or not TS_VALUE.fullmatch(value):
            raise ValueError(f"generator produced an invalid member {key}={value}")
    traceparent = f"00-{case['trace_id']:032x}-{case['parent_id']:016x}-0{int(case['sampled'])}"
    headers = [("traceparent", traceparent), ("tracestate", inbound)]

    outbound = test_library.dd_make_child_span_and_get_headers(headers)

    context = f"inbound tracestate {inbound!r}, outbound {outbound.get('tracestate')!r}"
    if "tracestate" not in outbound:
        raise Failure("no outbound tracestate", context)
    out = tracestate_members(outbound["tracestate"])
    if len(out) > 32:
        raise Failure("more than 32 members", context)
    dd_count = [key for key, _ in out].count("dd")
    if not (dd_count == 0 and dd_may_drop) and (dd_count != 1 or out[0][0] != "dd"):
        raise Failure("not exactly one leading dd member", context)
    if dd_count and len(out[0][1]) > 256:
        raise Failure("dd value over 256 chars", f"{len(out[0][1])} chars in {context}")
    for key, value in out:
        if not TS_KEY.fullmatch(key) or not TS_VALUE.fullmatch(value) or len(value) > 256:
            raise Failure("malformed member", f"{key}={value!r} in {context}")
    if out[dd_count:] != foreign:
        raise Failure("foreign members not passed through", context)


@features.not_reported
@scenarios.parametric
class Test_Ephyra_Tracestate:
    @features.w3c_headers_injection_and_extraction
    @pytest.mark.parametrize("library_env", [library_env({})])
    def test_tracestate(self, test_library: APMLibrary) -> None:
        run_property("tracestate", test_library, partial(check_tracestate, test_library))
