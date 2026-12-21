"""Ephyra property sampling.

`_dd.rule_psr` names the first rule of sampling_rules.json (the DD_TRACE_SAMPLING_RULES of the
library, every rate distinct) that the reference matcher selects.

case {"probes": [{"rule", "metric", "value"}]}: one root span per probe, with rule `rule`'s single tag (meta, or
metric if `metric`) or field set to `value`.
"""

from functools import partial
import json
import re

from tests.parametric.conftest import APMLibrary
from tests.parametric.ephyra.utils import Discard, Failure, library_env, load_json, run_property
from utils import TestAgentAPI, features, pytest, scenarios
from utils.docker_fixtures.spec.trace import SAMPLING_RULE_PRIORITY_RATE


SAMPLING_RULES: list[dict] = load_json("sampling_rules")
for _rule in SAMPLING_RULES:
    for _pattern in [_rule.get(f) for f in ("service", "name", "resource")] + list(_rule.get("tags", {}).values()):
        if _pattern is not None and _pattern.count("*") > 3:
            raise ValueError(f"keep the rule bank small: {_rule}")


# Reference semantics: the tag sampling RFC (Feb 2024 revision) cited by test_trace_sampling.py, as encoded by
# Test_Trace_Sampling_Tags_Feb2024_Revision and dd-trace-py (ddtrace/internal/glob_matching.py, sampling_rule.py):
# "*" is any sequence, "?" one character, nothing else is special, case-insensitive, the whole subject must match;
# a rule's tag must be present; an integer-valued metric is matched as str(int(v)), another metric only by an
# all-"*" pattern.
DEFAULT_FIELDS = {"service": "ephyra", "name": "ephyra.span", "resource": "ephyra.res"}
FIELDS = tuple(DEFAULT_FIELDS)


class Ambiguous(Exception):  # noqa: N818
    """The reference does not decide this probe (non-integer metric vs a "?" wildcards-only pattern)."""


def glob_match(pattern: str, subject: str) -> bool:
    regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern.lower())
    return re.fullmatch(regex, subject.lower(), re.DOTALL) is not None


def tag_match(pattern: str, value: str | float | None) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return glob_match(pattern, value)
    if float(value).is_integer():
        return glob_match(pattern, str(int(value)))
    if set(pattern) == {"*"}:
        return True
    if set(pattern) <= {"*", "?"}:
        raise Ambiguous
    return False


def reference_rule(rules: list[dict], fields: dict[str, str], tag: tuple[str, str | float] | None) -> int:
    for i, rule in enumerate(rules):
        if not all(glob_match(rule[f], fields[f]) for f in FIELDS if f in rule):
            continue
        if all(tag_match(p, tag[1] if tag and tag[0] == k else None) for k, p in rule.get("tags", {}).items()):
            return i
    raise ValueError("the rule bank has no catch-all")


def rule_str(rules: list[dict], i: int | None) -> str:
    return "none" if i is None else f"#{i} {json.dumps(rules[i])}"


def check_sampling(test_library: APMLibrary, test_agent: TestAgentAPI, case: dict) -> None:
    rules = SAMPLING_RULES
    probes = []
    for probe in case["probes"]:
        rule = rules[probe["rule"]]
        if probe["value"] == "":
            raise Discard("empty value (tracers may drop it, which is a different question)")
        fields = dict(DEFAULT_FIELDS)
        tag = None
        if "tags" in rule:
            tag = (next(iter(rule["tags"])), probe["value"])
        else:
            fields[next(f for f in FIELDS if f in rule)] = probe["value"]
        probes.append((probe, fields, tag))

    test_agent.clear()
    span_ids = []
    for probe, fields, tag in probes:
        with test_library.dd_start_span(
            name=fields["name"], service=fields["service"], resource=fields["resource"]
        ) as span:
            if tag is not None:
                if probe["metric"]:
                    span.set_metric(tag[0], tag[1])
                else:
                    span.set_meta(tag[0], tag[1])
        span_ids.append(span.span_id)
    test_library.dd_flush()
    spans = {span["span_id"]: span for trace in test_agent.wait_for_num_traces(len(probes)) for span in trace}

    rates = [rule["sample_rate"] for rule in rules]
    for (probe, _, tag), span_id in zip(probes, span_ids, strict=True):
        span = spans[int(span_id)]
        try:
            expected = reference_rule(rules, {f: span[f] for f in FIELDS}, tag)
        except Ambiguous:
            continue
        psr = span["metrics"].get(SAMPLING_RULE_PRIORITY_RATE)
        actual = next((i for i, r in enumerate(rates) if psr is not None and abs(psr - r) < 1e-6), None)
        if actual == expected:
            continue
        if tag is None:
            what = next(f for f in FIELDS if f in rules[probe["rule"]])
        elif not probe["metric"]:
            what = "meta"
        else:
            what = "integer metric" if float(tag[1]).is_integer() else "non-integer metric"
        actual_tags = rules[actual].get("tags", {}) if actual is not None else {}
        if actual is None:
            kind = "rule_psr matches no rule"
        elif expected == probe["rule"]:
            kind = f"{what}: matching rule not applied"
        elif actual == probe["rule"]:
            kind = f"{what}: non-matching rule applied"
        elif actual_tags and (tag is None or tag[0] not in actual_tags):
            kind = "a rule on an absent tag applied"
        else:
            kind = f"{what}: another rule applied"
        raise Failure(
            kind,
            f"value {probe['value']!r} ({'metric' if probe['metric'] else 'meta'}) for rule {probe['rule']}, "
            f"span { ({f: span[f] for f in FIELDS}) }: expected {rule_str(rules, expected)}, "
            f"got rule_psr={psr} ({rule_str(rules, actual)})",
        )


@features.not_reported
@scenarios.parametric
class Test_Ephyra_Sampling:
    @features.trace_sampling
    @pytest.mark.parametrize(
        "library_env",
        [
            library_env(
                {
                    "DD_TRACE_SAMPLING_RULES": json.dumps(SAMPLING_RULES),
                    "DD_TRACE_RATE_LIMIT": "1000000",
                    "DD_TRACE_STATS_COMPUTATION_ENABLED": "false",
                }
            )
        ],
    )
    def test_sampling(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        run_property("sampling", test_library, partial(check_sampling, test_library, test_agent))
