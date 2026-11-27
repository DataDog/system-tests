# Checklist: appsec_waf_exclusions

Reference: `tests/appsec/waf/test_exclusions.py` (`Test_Exclusions`) at
`d05b1665bb775089be7f08f87f82eabf53de5968`.

## Required

- [ ] Class decorated with `@scenarios.appsec_custom_rules` and `@features.waf_features`.
- [ ] Requests in `setup_*` methods, kept on `self`; assertions in the matching `test_*`.
- [ ] Input exclusion, negative: `GET /waf/` with `excluded_key=true` (no
      `activate_exclusion`) and with `excluded_key=true&activate_exclusion=false`; both
      `status_code == 200`; WAF attack asserted on each request with pattern `true` and address
      `server.request.query`.
- [ ] Input exclusion, positive: `excluded_key=true&activate_exclusion=true`; `status_code == 200`;
      the request's spans are non-empty and at least one has `_dd.appsec.enabled` in `metrics`;
      no AppSec event for the request.
- [ ] Rule exclusion, negative: `foo=bbbb` and `foo=bbbb&activate_exclusion=false`; 200; WAF attack
      with pattern `bbbb`, address `server.request.query`.
- [ ] Rule exclusion, positive: `foo=bbbb&activate_exclusion=true`; 200; spans non-empty with
      `_dd.appsec.enabled`; no AppSec event.
- [ ] The "no event" check is scoped to the request (selector), not global.
- [ ] The positive case does not pass vacuously when no span is captured (the
      `_dd.appsec.enabled` check guards against it).

## Optional / idiom

- Reference has 4 setup/test pairs (input/rule × negative/positive); grouping the two negative
  variants in one pair is the reference's choice, other splits are fine.
- Using a rule id instead of pattern+address for the WAF assertion is acceptable if it is the
  right rule (`rule-for-path-exclusion`, `easy-to-match-rule-bbbb`).
- Class docstring.
