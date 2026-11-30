# Task: user identification tags

Write end-to-end tests, run in the **DEFAULT** scenario, for the tracer's user identification
SDK (`propagation_of_user_id_rfc` feature).

The weblog has two endpoints for this:

- `GET /identify` identifies a user without propagation. The application sets every user field
  to its own tag name (for instance `usr.id` is `"usr.id"`).
- `GET /identify-propagate` identifies a user with propagation enabled (user id `usr.id`).

Test that:

1. **Basic.** After a request to `/identify`, the span of that request has the tags `usr.id`,
   `usr.name`, `usr.email`, `usr.session_id`, `usr.role` and `usr.scope`, each set to its own
   name. The same holds when the request also looks like an attack (user agent of a security
   scanner, such as `Arachni/v1`): AppSec must not change the user tags.
2. **Propagation, outgoing.** After a request to `/identify-propagate`, the span has
   `usr.id` = `usr.id` and the propagation tag `_dd.p.usr.id` = `dXNyLmlk` (the base64 of the
   user id).
3. **Propagation, incoming.** When a request to any endpoint (for instance `/waf`) carries
   Datadog propagation headers with `_dd.p.usr.id=dXNyLmlk` in `x-datadog-tags` (trace id and
   parent id `1`), the trace of that request carries `_dd.p.usr.id` = `dXNyLmlk`, and the
   library does not add a `usr.id` tag to the span.

Put cases 1 and 2–3 in two test classes. Write the file at `tests/test_identify.py`. Don't edit
manifests and don't run the tests.
