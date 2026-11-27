# Task: WAF exclusions

Write end-to-end tests, run in the **APPSEC_CUSTOM_RULES** scenario, for WAF rule exclusions
(`waf_features` feature).

In this scenario the library loads the rules file `tests/appsec/custom_rules.json`. Besides the
rules, it declares two exclusions, both active only when the query parameter
`activate_exclusion` is `true`:

- an **input exclusion**: the query parameter `excluded_key` is not inspected for the rules
  tagged `path-exclusion-flow` (the rule `rule-for-path-exclusion` matches `excluded_key=true`);
- a **rule exclusion**: the rule `easy-to-match-rule-bbbb` (matches `bbbb` in the query) is
  disabled.

Requests go to the weblog's `/waf/` endpoint. Test, for each exclusion:

1. **Negative case.** When the exclusion is not active (`activate_exclusion` missing, or set to
   `false`), the request succeeds and the WAF reports an attack on the matching query value
   (`true` for `excluded_key`, `bbbb` for `foo`) at address `server.request.query`. Cover both
   variants (missing and `false`).
2. **Positive case.** When `activate_exclusion=true`, the request succeeds, AppSec is enabled on
   the request's spans (they carry the `_dd.appsec.enabled` metric), but no AppSec event is
   reported for the request.

Write the file at `tests/appsec/waf/test_exclusions.py`. Don't edit manifests and don't run the
tests.
