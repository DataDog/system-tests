# Checklist: profiling_payloads

Reference: `tests/test_profiling.py` (`Test_Profile`) at `d05b1665bb775089be7f08f87f82eabf53de5968`.

## Required

- [ ] Class decorated with `@scenarios.profiling`, `@features.profiling` and `@features.dd_profiling_enabled`;
      `@features.process_tags` on the two process tags test methods only.
- [ ] The load (100 × `GET /make_distant_call?url=http://weblog:7777`) runs in setup methods, **once** for all
      tests (reference: a static `_common_setup` guarded by a class flag, called by every `setup_*`), not once per
      test.
- [ ] One `setup_x` per `test_x` (four pairs), even if they share the load.
- [ ] Library test: every payload the library sent on the profiling path (`/profiling/v1/input` today) is
      checked, not just one; fails if there is none.
- [ ] Agent test: every payload the agent sent to the backend on the profile path (`/api/v2/profile` today) is
      checked; fails if there is none. Read from what the backend received, not from the library side.
- [ ] Event part found by `content-disposition` containing `name="event"` (header names case-insensitive);
      `start` and `end` present and matching the timestamp format (regex with optional fraction, `Z`).
- [ ] A payload with no event part fails.
- [ ] Process tags tests: profiles forwarded to the backend; only parts with an `application/json` content
      type; `process_tags` checked for `entrypoint.name:`; the `svc` variant also requires `svc.auto:` or
      `svc.user`; fails when no profile was received.

## Optional / idiom

- Reusing the shared process tags validators (`validate_process_tags`, `validate_process_tags_svc`) instead of
  re-implementing the checks.
- Reading the agent's profiles through the decoded getter (`get_profiling_data`) or the raw payloads with a
  path filter: both fine.
- A shared validator function for the event part, used by the library and agent tests.
- `logger.debug` of the checked file names.
