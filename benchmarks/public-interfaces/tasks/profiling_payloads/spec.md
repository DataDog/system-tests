# Task: profiling payloads

Write end-to-end tests, run in the **PROFILING** scenario, for the profiler (features `profiling` and
`dd_profiling_enabled`). In this scenario the library profiles the weblog and uploads a profile every 10
seconds; the agent forwards the profiles to the backend.

Generate some load once, shared by every test of the class: 100 requests to the weblog endpoint
`GET /make_distant_call` with `url=http://weblog:7777`.

Profiles are multipart payloads. One part, whose `content-disposition` header has `name="event"`, is a JSON
document describing the profile. Test that:

1. **Library → agent.** In every profile the library sends to the agent, the event part has a `start` and an
   `end` field, both timestamps like `2024-01-31T12:34:56Z` or `2024-01-31T12:34:56.123456789Z`. A profile
   without an event part is a failure, and so is the absence of any profile.
2. **Agent → backend.** The same holds for every profile the agent forwards to the backend.
3. **Process tags** (feature `process_tags`, on these two tests only). In the profiles forwarded to the backend,
   every JSON part (content type `application/json`) has a `process_tags` field whose value:
   - contains `entrypoint.name:` (first test);
   - contains `entrypoint.name:`, and also tells how the service name was set, `svc.auto:` or `svc.user`
     (second test).
   No profile at all is a failure.

Write the file at `tests/test_profiling.py`. Don't edit manifests and don't run the tests.
