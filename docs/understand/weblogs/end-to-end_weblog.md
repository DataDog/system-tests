# End-to-End Weblogs

A weblog is a web app that system uses to test the library. It mimics what would be a real instrumented HTTP application. A weblog app is required for each platform that the system tests will test. The weblog must implement a number of different endpoints.
Weblog implementations are located in `utils/docker/<language>`.

> Note: a separate document describes [GraphQL Weblog](./graphql_weblog.md).

## Disclaimer

This document describes endpoints implemented on weblog. Though, it's not a complete description, and can contain mistakes. The source of truth are the test itself. If a weblog endpoint passes system tests, then you can consider it as ok. And if it does not pass it, then you must correct it, even if it's in line with this document.

**You are strongly encouraged to help others by submitting corrections when you notice issues with this document.**

## Endpoints

All these endpoints must respond `200` unless noted otherwise. If content is not specified, it means that it is not tested. But for coherence, the most used content should be documented.

### \[GET, POST\] /

The response must include the following headers:

```
content-type: text/plain
content-length: 13
```

The following text must be written to the body of the response:

```
Hello world!\n
```

### GET /add_event

Add a span event to the request root span, with any name and attribute values.

### GET /headers

This endpoint must set the following headers:

```
content-type: text
content-length: 16
content-language: en-US
```

Note: The content length must be present, whatever the value as long as it's numeric.

The following text may be written to the body of the response:

```
Hello headers!\n
```

### GET /html

This endpoint returns an HTML page instead of a JSON response. It is used to test features that require HTML content, such as RUM (Real User Monitoring) auto-injection.

**Important:** This is a server-rendered HTML endpoint, not a REST/JSON endpoint. The tracer may inject additional scripts (like the RUM SDK) into the HTML response when RUM injection is enabled.

The response content type must be `text/html`.

The HTML content **must** be :

```html
<!DOCTYPE html>
<html>
<head>
    <title>Hello</title>
</head>
<body>
    <h1>Hello</h1>
</body>
</html>
```

**Note:** When RUM injection is enabled via environment variables (`DD_RUM_ENABLED=true`), the tracer will automatically inject the RUM SDK script into the HTML response.

### GET /identify

This endpoint must set the following tags on the local root span:

```
usr.id
usr.email
usr.name
usr.session_id
usr.role
usr.scope
```

The value of each tag should be the tag name, for example `usr.id` should be set to `usr.id`.

### GET /identify-propagate

This endpoint must set the following tags on the local root span:

```
_dd.p.usr_id
```

The value of `_dd.p.usr.id` should be `dXNyLmlk`, which is the base64 encoding of `usr.id`.

### GET /params/%s

This endpoint must accept a parameter that is a string and is part of the URL path.

The following text may be written to the body of the response:

```
Hello world!\n
```

### GET /sample_rate_route/%i

This endpoint must accept a parameter `i` as an integer.

The following text may be written to the body of the response:

```
Hello world!\n
```

### GET /api_security/sampling/%i

This endpoint is used for API security sampling and must accept a parameter `i` as an integer.

The response status code must be `i`.

The response body may contain the following text:

```
Hello!\n
```

### GET /api_security_sampling/%i

This endpoint is used in conjunction with `GET /api_security/sampling/%i` for API security sampling and must accept a parameter `i` as an integer.

The response body may contain the following text:

```
OK\n
```

### GET /api_security/multi-params-in-segment/{id}.{format}

This endpoint is used to test two mandatory path parameters within a single URL segment (RFC-1103, amended by RFC-1125).

The route must declare both `id` and `format` as path parameters within the same URL segment, separated by a literal `.`. The tracer must keep them separate, with the `.` between them: `_dd.appsec.normalized_route` must be `/api_security/multi-params-in-segment/{id}.{format}`.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/optional-params/{id} and /api_security/optional-params/{id}.{format}

These two routes together test optional path parameters (RFC-1125).

- `/api_security/optional-params/{id}` — mandatory parameter only; `_dd.appsec.normalized_route` must be `/api_security/optional-params/{id}`.
- `/api_security/optional-params/{id}.{format}` — both `id` and `format` in the same segment; `_dd.appsec.normalized_route` must be `/api_security/optional-params/{id}.{format}`.

Frameworks with native optional-parameter support (e.g. Express `:id.:format?`, Rails `/:id(.:format)`) may declare these as a single route with an optional second sub-parameter. Frameworks without that support must declare them as two separate routes with the same handler.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/static-text/user-{id}

This endpoint tests static text in a URL segment (RFC-1125). The route must declare the segment as the literal `user-` followed by the path parameter `id` (e.g. Express `user-:id`, Flask `user-<id>`, Laravel/Symfony `user-{id}`). `_dd.appsec.normalized_route` must be `/api_security/static-text/user-{id}`.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/optional-segment/{id} and /api_security/optional-segment/{id}/{tab}

These routes test an optional path parameter in a segment of its own (RFC-1125). The route must declare `id` as mandatory and `tab` as optional (e.g. Laravel `{id}/{tab?}`, Express `:id/:tab?`, Rails `:id(/:tab)`). Frameworks without optional-parameter support must declare two routes with the same handler.

- `/api_security/optional-segment/1` — `_dd.appsec.normalized_route` must be `/api_security/optional-segment/{id}`.
- `/api_security/optional-segment/1/posts` — `_dd.appsec.normalized_route` must be `/api_security/optional-segment/{id}/{tab}`.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/three-params/{a}-{b}-{c}

This endpoint tests three path parameters in one URL segment, separated by literal `-` (RFC-1125 test 13). For `/api_security/three-params/1-2-3`, `_dd.appsec.normalized_route` must be `/api_security/three-params/{a}-{b}-{c}`.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/version/v{version}/items and /api_security/files/{name}.json

These endpoints test static text before and after the parameter of a segment (RFC-1125 tests 7 and 8). The literal `v` and `.json` are part of the route declaration.

- `/api_security/version/v2/items` — `_dd.appsec.normalized_route` must be `/api_security/version/v{version}/items`.
- `/api_security/files/report.json` — `_dd.appsec.normalized_route` must be `/api_security/files/{name}.json`.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/search and /api_security/search.{format}

These routes test an optional parameter after static text in the same segment (RFC-1125 tests 19 and 20). The route must declare `format` as optional after the literal `search.` (e.g. Laravel `search.{format?}`, Rails `search(.:format)`); frameworks without optional-parameter support must declare two routes with the same handler.

- `/api_security/search` — `_dd.appsec.normalized_route` must be `/api_security/search`.
- `/api_security/search.json` — `_dd.appsec.normalized_route` must be `/api_security/search.{format}`.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/optional-chain, /api_security/optional-chain/{x} and /api_security/optional-chain/{x}/{y}

These routes test several optional parameters in a row (RFC-1125 tests 21-23). The route must declare `x` and `y` as optional (e.g. Laravel `{x?}/{y?}`, Express `:x?/:y?`); frameworks without optional-parameter support must declare three routes with the same handler.

- `/api_security/optional-chain` — `_dd.appsec.normalized_route` must be `/api_security/optional-chain`.
- `/api_security/optional-chain/1` — `_dd.appsec.normalized_route` must be `/api_security/optional-chain/{x}`.
- `/api_security/optional-chain/1/2` — `_dd.appsec.normalized_route` must be `/api_security/optional-chain/{x}/{y}`.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/catch-all/{path}

This endpoint tests a catch-all parameter (RFC-1125). The route must take the whole remainder of the path, including `/`, as one parameter: the framework's catch-all syntax (e.g. Express `*path`, Rails `*path`, ASP.NET `{*path}`, gin `*path`), or a parameter whose requirement accepts `/` where the framework has no catch-all (e.g. Laravel `{path}` with `where('path', '.*')`, Symfony `{path}` with requirement `.+`). For `/api_security/catch-all/a/b/c.txt`, `_dd.appsec.normalized_route` must be `/api_security/catch-all/{<name>}`, with one parameter whose name the framework gives it.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/encoded/café

This endpoint tests static text with a non-ASCII character in a URL segment (RFC-1125 test 9). The route must be declared as the literal path `/api_security/encoded/café` (`é` is U+00E9). The matching request URL is `/api_security/encoded/caf%C3%A9`. The tracer must percent-encode the non-ASCII byte as UTF-8 with uppercase hex: `_dd.appsec.normalized_route` must be `/api_security/encoded/caf%C3%A9`.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/param-names/{user-id}/{user_id}

This endpoint tests parameter-name normalization and collision resolution (RFC-1125 tests 30 and 32). The route must declare two path parameters in order: the first with a name containing a character outside `A-Z a-z 0-9 _` (e.g. the dash in `user-id`), and the second named exactly `user_id`. The tracer must substitute the out-of-range character with `_`, which collides with the declared `user_id`; the first parameter then gets the smallest free `_N` suffix. For `/api_security/param-names/1/2`, `_dd.appsec.normalized_route` must be `/api_security/param-names/{user_id_2}/{user_id}`.

Frameworks whose routers reject non-word characters in parameter names (e.g. Laravel 11, Symfony 7) cannot implement this endpoint; declare the manifest entry as `incomplete_test_app` instead of `missing_feature`.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /api_security/drafts and /api_security/drafts/preview

These routes test an optional part made only of static text (RFC-1125 tests 26-27). The route must declare `/preview` as an optional segment with no parameter (e.g. Rails `/drafts(/preview)`); frameworks without optional-static-segment support must declare two routes with the same handler.

- `/api_security/drafts` — `_dd.appsec.normalized_route` must be `/api_security/drafts`.
- `/api_security/drafts/preview` — `_dd.appsec.normalized_route` must be `/api_security/drafts/preview`.

The response status code must be `200` and the response body must contain:

```
ok
```

### GET /endpoint_fallback

This endpoint tests RFC-1076: API Security sampling fallback behavior when
`http.route` is absent. The endpoint behavior is controlled by the `case` query
parameter.

- Query parameter `case`: Required. Specifies which test case to execute. Valid
  values:

1. **with_route**: Tests that `http.route` is used for sampling when present
   - Sets: `http.route = "/users/{id}/profile"`
   - Response: 200 OK

2. **with_endpoint**: Tests fallback to `http.endpoint` when `http.route` is
absent
   - Sets: `http.endpoint = "/api/products/{param:int}"`
   - Does NOT set: `http.route`
   - Response: 200 OK

3. **404**: Tests that `http.endpoint` is NOT used for sampling when status is
404
   - Sets: `http.endpoint = "/api/notfound/{param:int}"`
   - Does NOT set: `http.route`
   - Response: 404 Not Found

4. **computed**: Tests on-demand endpoint computation from URL
   - Sets: `http.url =
     "http://localhost:8080/endpoint_fallback_computed/users/123/orders/456"`
   - Does NOT set: `http.route` or `http.endpoint`
   - **Important**: The endpoint is computed internally for sampling but must
     NOT be added as a span tag
   - Response: 200 OK

### GET /external_request
### POST /external_request
### TRACE /external_request
### PUT /external_request

This endpoint is used for downstream requests test, using an addtional component hosting a fastapi application defined in `/utils/build/docker/internal_server/app.py`

It must open a request on `http://internal_server:8089/mirror/{status}{url_extra}` with the same method as the method used to call this endpoint (GET, POST, TRACE or PUT).

If a body was sent, it must also be sent to `internal_server` with the same content type. (whatever is the method used)

All query parameters received must be sent as headers to the `internal_server` request except for:
- `status` whose value must be used in the first path parameter (if status is missing, use `200` by default)
- `url_extra` whose value must be appended to the `internal_server` url (if missing, use an empty string)

It must always return a 200 status code.

if the request to `internal_server` was a success (2xx code), it must return a json body as a map with 3 keys:
- `status` the status code of the `internal_server` response
- `payload` the parsed json content of the `internal_server` reponse body (it can be assumed it's always a json body)
- `headers` the headers of the `internal_server` response as a map

if the request to `internal_server` is a failure, it must return a json body with 2 keys:
- `status` the status code of the `internal_server` response if available or a null value
- `error` a string describing the error, for debug purposes

### GET /external_request/body_limit/{failure_reason}
### POST /external_request/body_limit/{failure_reason}
### TRACE /external_request/body_limit/{failure_reason}
### PUT /external_request/body_limit/{failure_reason}

Same behavior as `/external_request`, but the downstream call targets `http://internal_server:8089/downstream_response/{failure_reason}`.

Supported `{failure_reason}` values (defined in `internal_server`):
- `invalid_content_type`
- `content_length_missing`
- `content_length_too_big`

Unknown values must return HTTP 404 with a json error body.

### GET /external_request/redirect

This endpoint tests HTTP redirect chains with downstream requests, using the fastapi application in `/utils/build/docker/internal_server/app.py`

Query parameters:
- `totalRedirects`: number of redirects (default 0)

The endpoint calls `/redirect?totalRedirects={totalRedirects}` and follows all 302 redirects until receiving a 200 response.

How it works:
- `/redirect` decrements `totalRedirects` and redirects to itself until `totalRedirects=0`
- When `totalRedirects=0`, redirects to `/mirror/200` which returns 200 OK

Example with `totalRedirects=2`:
1. `/redirect?totalRedirects=2` → 302
2. `/redirect?totalRedirects=1` → 302
3. `/redirect?totalRedirects=0` → 302
4. `/mirror/200` → 200 OK

Total: 4 downstream requests (totalRedirects + 2).

All query parameters are sent as headers to `internal_server` requests.

Returns 200 status code.

### GET /spans

The endpoint may accept two query string parameters:

* `repeats` - this is the number of spans that should be manually created (default `1`). Span must be flattened (not nested)
* `garbage` - this is the number of tags that should be added to each a span (default `1`). Tag must be of the form `garbage{i}: Random string`, `i` starting at `0`

The following text should be written to the body of the response:

```
Generated {repeats} spans with {garbage} garbage tags\n
```

Where `repeats` and `garbage` are the parameters read from the query string.

### GET /sqli

The endpoint must accept a query string parameter `q`. This parameter should be used as part of a query that is executed against a real database (to ensure a database span is created).

The output of the query should be written to the body of the response.

### GET /status

The endpoint must accept a query string parameter `code`, which should be an integer. This parameter will be the status code of the response message.

### \[All HTTP verbs\] /waf

This is a generic endpoint. It must accept all methods, all content types, all queries and all sub paths, including empty ones.

The following text should be written to the body of the response:

```
Hello world!\n
```

In particular, it accepts and parse JSON and XML content. A typical XML content is :

```xml
<?xml version='1.0' encoding='utf-8'?>
<string attack="attr">
    content
</string>
```

### \[GET, POST, OPTIONS\] /tag_value/:tag_value/:status_code

This endpoint must accept two required parameters (the first is a string, the second is an integer) and are part of the URL path.

Make sure the parameters are name :tag_value and :status_code. Those values are use for the test in tests/appsec/api_security/test_schemas.py

This endpoint must accept all query parameters and all content types.

The first path parameter must be written in the span with the tag `appsec.events.system_tests_appsec_event.value` and the parameter as value.

The second path parameter must be used as a response status code.

All query parameters (key, value) must be used as (key, value) in the response headers.

The response for this endpoint must be:

```
Value tagged
```

**There is one exception**

The exception was introduced for testing API Security response body

If the first string parameter (:tag_value) starts with `payload_in_response_body` and the method is `POST`.

Then the response should contain json with the format:

```
{"payload": payload}
```

where payload is the parsed body of the request

Make sure to specify the Content-Type header as `application/json`

#### Example

```
/tag_value/tainted_value/418?Content-Language=fr&custom_field=myvalue
```

must set the appropriate tag in the span to `tainted_value` and return a response with the teapot code with response headers populated with `Content-Language=fr` and `custom_field=myvalue`.

The goal is to be able to easily test if a request was blocked before reaching the server code or after by looking at the span and also test security rules on response status code or response header content.

### GET /iast/insecure-cookie/test_secure

This endpoint should set at least one cookie with all security flags (Secure, HttpOnly, SameSite=Strict) to prevent any vulnerabilities from being detected.

### GET /iast/insecure-cookie/test_insecure

This endpoint should set a cookie with all security flags except Secure, to detect only the INSECURE_COOKIE vulnerability.

### POST /iast/insecure-cookie/custom_cookie

This endpoint should set a cookie with the name and value coming from the request body (using the cookieName and cookieValue properties), with all security flags except Secure, to detect only the INSECURE_COOKIE vulnerability.

### GET /iast/insecure-cookie/test_empty_cookie

This endpoint should set a cookie with empty cookie value without Secure flag, INSECURE_COOKIE vulnerability shouldn't be detected.

### GET /iast/insecure_hashing/deduplicate

Parameterless endpoint. This endpoint contains a vulnerable source code line (weak hash) in a loop with at least two iterations.

### GET /iast/insecure_hashing/multiple_hash

Parameterless endpoint. This endpoint contains 2 different insecure hashing operations (for example md5 and sha1). These operations are located in different points of the executed source code.

### GET /iast/insecure_hashing/test_secure_algorithm

The endpoint executes a unique operation of String hashing with secure SHA-256 algorithm

The endpoint executes a unique operation of String hashing with given algorithm name

### GET /iast/insecure_hashing/test_md5_algorithm

The endpoint executes a unique operation of String hashing with unsecure MD5 algorithm

### GET /iast/hardcoded_secrets/test_insecure

Parameterless endpoint. This endpoint contains a hardcoded secret. The declaration of the hardcoded secret should be sufficient to trigger the vulnerability, so returning it in the response is optional.

### GET /iast/no-httponly-cookie/test_secure

This endpoint should set at least one cookie with all security flags (Secure, HttpOnly, SameSite=Strict) to prevent any vulnerabilities from being detected.

### GET /iast/no-httponly-cookie/test_insecure

This endpoint should set a cookie with all security flags except HttpOnly, to detect only the NO_HTTPONLY_COOKIE vulnerability.

### GET /iast/no-httponly-cookie/test_empty_cookie

This endpoint should set a cookie with empty cookie value without HttpOnly flag, NO_HTTPONLY_COOKIE vulnerability shouldn't be detected.

### POST /iast/no-httponly-cookie/custom_cookie

This endpoint should set a cookie with the name and value coming from the request body (using the cookieName and cookieValue properties), with all security flags except HttpOnly, to detect only the NO_HTTPONLY_COOKIE vulnerability.

### GET /iast/no-samesite-cookie/test_secure

This endpoint should set at least one cookie with all security flags (Secure, HttpOnly, SameSite=Strict) to prevent any vulnerabilities from being detected.

### GET /iast/no-samesite-cookie/test_insecure

This endpoint should set a cookie with all security flags except SameSite=Strict, to detect only the NO_SAMESITE_COOKIE vulnerability.

### GET /iast/no-samesite-cookie/test_empty_cookie

This endpoint should set a cookie with empty cookie value without SameSite=Strict flag, NO_SAMESITE_COOKIE vulnerability shouldn't be detected.

### POST /iast/no-samesite-cookie/custom_cookie

This endpoint should set a cookie with the name and value coming from the request body (using the cookieName and cookieValue properties), with all security flags except SameSite=Strict, to detect only the NO_SAMESITE_COOKIE vulnerability.

### POST /iast/path_traversal/test_insecure

The IAST smoke test sends the weblog’s existing `/var/log/system-tests` directory in the `path` form field. Each request should exercise the filesystem operation and return HTTP 200, including repeated requests for that directory.

### GET /iast/header_injection/reflected/exclusion

This endpoint should set the header whose name comes in the `reflected` field of the query string, with the reflected value of another header whose name comes in the `origin` field of the query string.

### GET /iast/header_injection/reflected/no-exclusion

Same behaviour as `/iast/header_injection/reflected/exclusion` but with separate specific cases to obtain a different vulnerability location to avoid deduplication.

### GET /iast/untrusted_deserialization/test_insecure

This endpoint should deserialize the value of the `name` query parameter with an unsafe deserializer, to detect the UNTRUSTED_DESERIALIZATION vulnerability. The tests send `name=example` and only check the reported vulnerability, so the endpoint may return an error status if the value can't be deserialized. Python uses `yaml.unsafe_load`, which accepts a plain string.

### GET /iast/untrusted_deserialization/test_secure

Parameterless endpoint. This endpoint should deserialize a constant value with the same deserializer as `/iast/untrusted_deserialization/test_insecure`, so the UNTRUSTED_DESERIALIZATION vulnerability shouldn't be detected. It must return a 200 status.

### GET /iast/sampling-by-route-method-count/:key

This endpoint must contain 15 different vulnerabilities, each on a separate line of code, regardless of their type, to test IAST vulnerability sampling and ensure different hash values are generated.

### GET /iast/sampling-by-route-method-count-2/:key

Exactly the same content as the previous one, in different route and with different vulnerability hashes.

This endpoint must contain 15 different vulnerabilities, each on a separate line of code, regardless of their type, to test IAST vulnerability sampling and ensure different hash values are generated.

### POST /iast/sampling-by-route-method-count/:key

Exactly the same content as the previous one, but POST instead of GET and with different vulnerability hashes.

This endpoint must contain 15 different vulnerabilities, each on a separate line of code, regardless of their type, to test IAST vulnerability sampling and ensure different hash values are generated.

### \[GET, POST\] /iast/source/*

This group of endpoints should trigger vulnerabilities detected by IAST with untrusted data coming from certain sources. The used vulnerability is irrelevant. It could be a command injection, SQL injection, or something else.

**Warning:** Note that each of these endpoints should trigger the vulnerability at a different line in the source code, otherwise, vulnerabilities will be deduplicated. So be careful with refactors.

#### GET /iast/source/parameter/test

A GET request using a `table` query parameter with any value. For example, `?table=users`.

#### POST /iast/source/parameter/test

A POST request using `table` as a form parameter with any value.

#### GET /iast/source/parametername/test

A GET request using `table` query parameter name, with any value. The test should retrieve the name itself (without it being hardcoded), and use the name, rather than the value.

#### POST /iast/source/parametername/test

A POST request using `user` form parameter name. See the GET-variant for the implementation.

#### GET /iast/source/header/test

A GET request using a header `table` with any value.

#### GET /iast/source/headername/test

A GET request using a header `table` with any value. It will use its name, without it being hardcoded.

#### GET /iast/source/cookievalue/test

A GET request using a cookie with name `table` and any value. The value must be used in the vulnerability.

#### GET /iast/source/cookiename/test

A GET request using a cookie with name `table` and any value. The name must be used in the vulnerability.

#### POST /iast/source/multipart/test

A multipart request uploading a file (with a file name).

#### POST /iast/source/body/test

A POST request which will receive the following JSON body:

```
{"name": "table", "value": "user"}
```

#### GET /iast/source/sql/test

An empty GET request that will execute two database queries, one to get a username and another to do a vulnerable SELECT using the obtained username.

### POST /iast/sc/*

These group of endpoints should trigger vulnerabilities detected by IAST with untrusted data coming from certain sources although the data is validated or sanitized by a configured security control

#### POST /iast/sc/s/configured

A post request using a parameter with a value that triggers a vulnerability. The value should be sanitized by a sanitizer security control configured for this vulnerability.

#### POST /sc/s/not-configured

A post request using a parameter  with a value that triggers a vulnerability. The value should be sanitized by a sanitizer security control that is not configured for this vulnerability.

#### POST /sc/s/all

A post request using a parameter with a value that triggers a vulnerability. The value should be sanitized by a sanitizer security control configured for all vulnerabilities.

#### POST /sc/iv/configured

A post request using a parameter with a value that triggers a vulnerability. The value should be validated by an input validator security control configured for this vulnerability.

#### POST /sc/iv/not-configured

A post request using a parameter with a value that triggers a vulnerability. The value should be validated by an input validator security control that is not configured for this vulnerability.

#### POST /sc/iv/all

A post request using a parameter  with a value that triggers a vulnerability. The value should be validated by an input validator security control configured for all vulnerabilities.

#### POST /sc/iv/overloaded/secure

A post request using two parameters that triggers a vulnerability. The values should be validated by an input validator security control with an overloaded method configured for all vulnerabilities.

#### POST /sc/iv/overloaded/insecure

A post request using two parameters that triggers a vulnerability. The values should be validated by an input validator security control with an overloaded method configured for other method signature.

#### POST /sc/s/overloaded/secure

A post request using a parameter with a value that triggers a vulnerability. The value should be sanitized by a sanitizer security control with an overloaded method configured for all vulnerabilities.

#### POST /sc/s/overloaded/insecure

A post request using a parameter with a value that triggers a vulnerability. The value should be sanitized by a sanitizer security control with an overloaded method configured for other method signature.

### GET /make_distant_call

This endpoint accepts a mandatory `url` parameter and an optional `method` parameter. `method` must be
uppercase and defaults to `GET` when omitted. It makes a request to `url` using that method.

For example, `/make_distant_call?url=http%3A%2F%2Fweblog%3A7777%2Fusers&method=POST` makes a `POST`
request to `http://weblog:7777/users`.

It returns a JSON response:

```js
{
    "url": "url",  // url in parameter
    "status_code": 200, // status code of the response
    "request_headers": {}, // request headers as a dict
    "response_headers": {} // response headers as a dict
}
```

### GET /grpc/call

This endpoint makes a traced unary gRPC call to the `weblog.Weblog/Unary` RPC (see `utils/grpc/weblog.proto`) to test HTTP → gRPC context propagation.

Expected query params:

- `target` (optional): gRPC `host:port` target. Defaults to `localhost:7778` (or `127.0.0.1:7778`).
- `downstream_url` (optional): URL forwarded in the gRPC request payload so the gRPC server performs an HTTP GET inside the RPC handler and returns the observed downstream HTTP headers.

The endpoint sends a `google.protobuf.Value` whose `string_value` is a JSON object:

```json
{
    "action": "context_propagation",
    "downstream_url": "http://localhost:7777/returnheaders"
}
```

When the `weblog.Weblog/Unary` gRPC server (listening on port `7778`) receives a `string_value` JSON object with `"action": "context_propagation"`, it captures the incoming gRPC request metadata and (when `downstream_url` is set) executes a traced HTTP GET to `downstream_url`. It returns a `google.protobuf.Value` whose `string_value` is a JSON object:

```json
{
    "headers": {}, // incoming gRPC metadata observed by the server (lowercase keys -> string or list of strings)
    "downstream_headers": {} // optional; parsed JSON response from downstream_url
}
```

`GET /grpc/call` returns `200` with `Content-Type: application/json` and that JSON body. All other `weblog.Weblog/Unary` inputs retain their default non-JSON string behavior.

### GET /trace/manual_keep_drop

This endpoint forces the sampling decision of the current trace, using the tracer's manual keep/drop
API (the `manual.keep` / `manual.drop` tags, or the equivalent idiomatic call in the library) applied
to the currently active span.

It accepts a mandatory query parameter `decision`, whose value must be either:

- `keep`: force the trace to be kept (`manual.keep`)
- `drop`: force the trace to be dropped (`manual.drop`)

Examples:

- `GET /trace/manual_keep_drop?decision=keep`
- `GET /trace/manual_keep_drop?decision=drop`

Once the decision has been applied, the endpoint makes an outgoing HTTP call to `http://localhost:7777/`,
so that tests can assert on the sampling decision propagated downstream. Unlike `/make_distant_call`
the target is not configurable. The response mirrors `/make_distant_call`, with a `200` status code:

```js
{
    "url": "http://localhost:7777/",  // the hardcoded downstream url
    "status_code": 200, // status code of the downstream response
    "request_headers": {}, // headers sent downstream, including the propagated sampling decision
    "response_headers": {} // headers of the downstream response
}
```

Any other value for `decision`, or a missing `decision` parameter, returns a `400` status code and
makes no downstream call.

### GET /otel_drop_in_baggage_api_otel
This endpoint accepts the following mandatory parameters:
- `url`: A URL to issue a downstream request to
- `baggage_remove`: A list of keys to remove from the current baggage (e.g. `key1,key2`)
- `baggage_set`: A list of keys to set on the current baggage (e.g. `key1=value2,key2=value2`)

Using the **OpenTelemetry Baggage API**, this endpoint updates the current baggage by first removing baggage items with the keys specified by the `baggage_remove` parameter then adding baggage items specified by the `baggage_set` parameter. Each modification must immediately update the current baggage, which can be done either by invoking static OpenTelemetry Baggage APIs (in some languages) or manually updating the current baggage after each modification.

Once the baggage modifications are made, an HTTP request is sent to the URL specified by the `url` parameter and the response should be returned in the same manner as the `GET /make_distant_call` endpoint.

### GET /otel_drop_in_baggage_api_datadog
This endpoint accepts the following mandatory parameters:
- `url`: A URL to issue a downstream request to
- `baggage_remove`: A list of keys to remove from the current baggage (e.g. `key1,key2`)
- `baggage_set`: A list of keys to set on the current baggage (e.g. `key1=value2,key2=value2`)

Using the **Datadog Baggage API**, this endpoint updates the current baggage by first removing baggage items with the keys specified by the `baggage_remove` parameter then adding baggage items specified by the `baggage_set` parameter. Each modification must immediately update the current baggage.

Once the baggage modifications are made, an HTTP request is sent to the URL specified by the `url` parameter and the response should be returned in the same manner as the `GET /make_distant_call` endpoint.

### GET /otel_drop_in_baggage_api_combined
This endpoint accepts the following mandatory parameters:
- `url`: A URL to issue a downstream request to
- `baggage_remove_datadog`: A list of keys to remove from the current baggage (e.g. `key1,key2`) using Datadog Baggage APIs
- `baggage_remove_otel`: A list of keys to remove from the current baggage (e.g. `key1,key2`) using OpenTelemetry Baggage APIs
- `baggage_set_datadog`: A list of keys to set on the current baggage (e.g. `key1=value2,key2=value2`) using Datadog Baggage APIs
- `baggage_set_otel`: A list of keys to set on the current baggage (e.g. `key1=value2,key2=value2`) using OpenTelemetry Baggage APIs

This endpoint modifies baggage by interweaving Baggage API calls in the following manner:
- Keys specified by `baggage_remove_datadog` are removed from the current Datadog Baggage
- Keys specified by `baggage_remove_otel` are removed from the current OpenTelemetry Baggage
- Items specified by `baggage_set_datadog` are added to the current Datadog Baggage
- Items specified by `baggage_set_otel` are added to the current OpenTelemetry Baggage

Once the baggage modifications are made, an HTTP request is sent to the URL specified by the `url` parameter and the response should be returned in the same manner as the `GET /make_distant_call` endpoint.

### GET /dbm

This endpoint executes database queries for [DBM supported libraries](https://docs.datadoghq.com/database_monitoring/guide/connect_dbm_and_apm/?tab=go#before-you-begin). A 200 response is returned if the query
is executed successfully.

Expected SQL query:

- For SqlServer: `SELECT @@version`
- For PostgreSQL & MySQL: `SELECT version()`

Expected query params:

- `integration`: Name of DBM supported library
  - Possible Values: `psycopg`
- `operation`: Method used to execute database statements
  - Possible Values: `execute`, `executemany`

Supported Libraries:

- Python:
  - [pyscopg](https://www.psycopg.org/docs/index.html) (Python PostgreSQL adapter)
- .NET:
  - [npgsql](https://www.nuget.org/packages/npgsql) (ADO.NET Data Provider for PostgreSQL)
  - [mysql](https://www.nuget.org/packages/MySql.Data) (ADO.NET driver for MySQL)
- PHP:
  - [pdo](https://www.php.net/manual/en/book.pdo.php) (Data Objects for accessing multiple databases)
  - [mysqli](https://www.php.net/manual/en/book.mysqli.php) (Extension that interacts with MySQL)

### GET /dsm

This endpoint executes database queries for DSM supported libraries. A 200 response with message "ok" is returned
if the produce and consume calls for the specified tech are started successfully. Otherwise, error messages will
be returned.

Expected query params:

- `integration`: Name of messaging tech
  - Possible Values: `kafka`, `rabbitmq`, `sqs`, `kinesis`, `sns`
- `message`: Specific message to produce and consume
- `topic`: Name of messaging topic (if using `integration=sns`)
- `queue`: Name of messaging queue (if using `integration=kafka|rabbitmq|sqs|sns (for sns->sqs tests)`)
- `stream`: Name of messaging stream (if using `integration=kinesis`)
- `exchange`: Name of messaging exchange (if using `integration=rabbitmq`)
- `routingKey`: Name of message routing key (if using `integration=rabbitmq`)
- `timeout`: Timeout in seconds

### GET /kafka/produce

This endpoint triggers Kafka producer calls.

Expected query params:

- `topic`: Name of the Kafka topic to which the message will be produced.
- `headers` (optional): JSON object mapping header names to string values to attach to the produced Kafka record.

### GET /kafka/consume

This endpoint triggers Kafka consumer calls and returns JSON with the consumed message and headers (`{"message": ..., "headers": {...}, "downstream_headers": {...}}`).

Expected query params:

- `topic`: Name of the Kafka topic from which the message will be consumed.
- `timeout`: Timeout in seconds for the consumer operation.
- `downstream_url` (optional): URL to call with an HTTP GET inside the consumer message handler; its JSON response is returned in `downstream_headers`.

### GET /sqs/produce

This endpoint triggers SQS producer calls.

Expected query params:

- `queue`: Name of the SQS queue to which the message will be produced.
- `message`: Specific message to be produced to the SQS queue.

### GET /sqs/consume

This endpoint triggers SQS consumer calls.

Expected query params:

- `queue`: Name of the SQS queue from which the message will be consumed.
- `timeout`: Timeout in seconds for the consumer operation.
- `message`: Specific message to be consumed from the SQS queue.

### GET /sns/produce

This endpoint triggers SNS producer calls.

Expected query params:

- `queue`: Name of the SQS queue associated with the SNS topic for message production.
- `topic`: Name of the SNS topic to which the message will be produced.
- `message`: Specific message to be produced to the SNS topic.

### GET /sns/consume

This endpoint triggers SNS consumer calls.

Expected query params:

- `queue`: Name of the SQS queue associated with the SNS topic for message consumption.
- `timeout`: Timeout in seconds for the consumer operation.
- `message`: Specific message to be consumed from the SNS topic.

### GET /kinesis/produce

This endpoint triggers Kinesis producer calls.

Expected query params:

- `stream`: Name of the Kinesis stream to which the message will be produced.
- `timeout`: Timeout in seconds for the producer operation.
- `message`: Specific message to be produced to the Kinesis stream.

### GET /kinesis/consume

This endpoint triggers Kinesis consumer calls.

Expected query params:

- `stream`: Name of the Kinesis stream from which the message will be consumed.
- `timeout`: Timeout in seconds for the consumer operation.
- `message`: Specific message to be consumed from the Kinesis stream.

### GET /rabbitmq/produce

This endpoint triggers RabbitMQ producer calls.

Expected query params:

- `queue`: Name of the RabbitMQ queue to which the message will be produced.
- `exchange`: Name of the RabbitMQ exchange to which the message will be produced.
- `routing_key`: Name of the RabbitMQ routing key for message production.
- `headers` (optional): JSON object mapping header names to string values to attach to the published AMQP message properties.

### GET /rabbitmq/consume

This endpoint triggers RabbitMQ consumer calls and returns JSON with the consumed message and headers (`{"message": ..., "headers": {...}, "downstream_headers": {...}}`).

Expected query params:

- `queue`: Name of the RabbitMQ queue from which the message will be consumed.
- `exchange`: Name of the RabbitMQ exchange from which the message will be consumed.
- `routing_key`: Name of the RabbitMQ routing key for message consumption.
- `timeout`: Timeout in seconds for the consumer operation.
- `downstream_url` (optional): URL to call with an HTTP GET inside the consumer delivery handler; its JSON response is returned in `downstream_headers`.

### GET /dsm/manual/produce

This endpoint sets a DSM produce operation manual API checkpoint. A 200 response with "ok" is returned along with the
base64 encoded context: `dd-pathway-ctx-base64`, which is returned within the response headers. Otherwise, error
messages will be returned.

Expected query params:

- `type`: Type of DSM checkpoint, typically the system name such as 'kafka'
- `target`: Target queue name

### GET /dsm/manual/produce_with_thread

This endpoint sets a DSM produce operation manual API checkpoint, doing so within another thread to ensure DSM context
API works cross-thread.  A 200 response with "ok" is returned along with the base64 encoded context:
`dd-pathway-ctx-base64`, which is returned within the response headers. Otherwise, error messages will be returned.

Expected query params:

- `type`: Type of DSM checkpoint, typically the system name such as 'kafka'
- `target`: Target queue name

### GET /dsm/manual/consume

This endpoint sets a DSM consume operation manual API checkpoint. The DSM base64 encoded context: `dd-pathway-ctx-base64`
should be included in the request headers under the `_datadog` header tag as a JSON formatted string. A 200 response with
text "ok" is returned upon success. Otherwise, error messages will be returned.

Expected query params:

- `type`: Type of DSM checkpoint, typically the system name such as 'kafka'
- `target`: Target queue name

### GET /dsm/manual/consume_with_thread

This endpoint sets a DSM consume operation manual API checkpoint, doing so within another thread to ensure DSM context
API works cross-thread. The DSM base64 encoded context `dd-pathway-ctx-base64` should be included in the request headers
under the `_datadog` header tag as a JSON formatted string. A 200 response with text "ok" is returned upon success.
Otherwise, error messages will be returned.

Expected query params:

- `type`: Type of DSM checkpoint, typically the system name such as 'kafka'
- `target`: Target queue name

### GET /user_login_success_event

This endpoint calls the appsec event tracking SDK function used for user login success.

By default, the generated event has the following specification:

- User ID: `system_tests_user`
- Metadata: `{metadata0: value0, metadata1: value1}`

Values can be changed with the query params called `event_user_id`.

### GET /user_login_failure_event

This endpoint calls the appsec event tracking SDK function used for user login failure.

By default, the generated event has the following specification:

- User ID: `system_tests_user`
- Exists: `true`
- Metadata: `{metadata0: value0, metadata1: value1}`

Values can be changed with the query params called `event_user_id` and `event_user_exists`.

### GET /custom_event

This endpoint calls the appsec event tracking SDK function used for custom events.

By default, the generated event has the following specification:

- Event name: `system_tests_event`
- Metadata: `{metadata0: value0, metadata1: value1}`

Values can be changed with the query params called `event_name`.

### POST /user_login_success_event_v2

This endpoint calls the v2 of appsec event tracking SDK function used for user login success with
the data coming in the request body.

The parameters in the body are:

- `login`: String with the login data
- `user_id`: String with user identifier
- `metadata`: Objet with the metadata

### POST /user_login_failure_event_v2

This endpoint calls the v2 of appsec event tracking SDK function used for user login failure with
the data coming in the request body.

The parameters in the body are:

- `login`: String with the login data
- `exists`: String with "true" or "false" value
- `metadata`: Objet with the metadata

### POST /custom_event_v2

This endpoint calls the v2 AppSec event tracking SDK function used for custom events with
data from the JSON request body.

The parameters in the body are:

- `event_name`: Event name, defaulting to `system_tests_event`.
- `metadata`: Optional object containing event metadata.

### GET /inferred-proxy/span-creation

This endpoint is supposed to be hit with the necessary headers that are used to create inferred proxy
spans for routers such as AWS API Gateway. Not including the headers means a span will not be created by the tracer
if the feature exists.

The endpoint supports the following query parameters:

- `status_code`: str containing status code to used in API response

The headers necessary to create a span with example values:
`x-dd-proxy-request-time-ms`: start time in milliseconds
`x-dd-proxy-path`: "/api/data",
`x-dd-proxy-httpmethod`: "GET",
`x-dd-proxy-domain-name`: "system-tests-api-gateway.com",
`x-dd-proxy-stage`: "staging",
`x-dd-proxy`: "aws-apigateway",

### GET /users

This endpoint calls the appsec blocking SDK functions used for blocking users. If the expected parameter matches one of
the possible values the WAF will return the proper action.

Expected query parameters:

- `user`: user id.
  - Possible values: `blockedUser`

### GET /load_dependency

This endpoint loads a module/package in applicable languages. It's mainly used for telemetry tests to verify that
the `dependencies-loaded` event is appropriately triggered.

### GET /sca/vulnerable-call

This endpoint triggers a call to a function tracked as vulnerable by a CVE in one of the application's
dependencies. Each language picks a suitable vulnerable dependency and target function for its ecosystem.
It is used by SCA runtime reachability tests to verify that calling a vulnerable function reports CVE
metadata with caller information in the telemetry `app-dependencies-loaded` payload.

### GET /sca/vulnerable-call-alt

Alternate call site for the same vulnerable function targeted by `/sca/vulnerable-call`. Used to
test first-hit-wins deduplication: when the same CVE is triggered from two different call sites, only the
first occurrence is reported in the `reached` array.

The Java Lambda weblogs also implement both SCA endpoints, using Junrar 7.5.5 kept as a separate JAR. The vulnerable class is preloaded during handler initialization.

### GET /log/library

This endpoint facilitates logging a message using a logging library. It is primarily designed for testing log injection functionality. Weblog apps must log using JSON format.

The following query parameters are optional:

- `msg`: Specifies the message to be logged. If not provided, the default message "msg" will be logged.
- `level`: Specifies the log level to be used. If not provided, the default log level is "info".
- `structured`: Specifies whether a log message should be generated via a structured or unstructured logger is used. If not provided the default value is True.

### GET /e2e_single_span

This endpoint will create two spans, a parent span (which is a root-span), and a child span.
The spans created are not sub-spans of the main root span automatically created by system-tests, but
they will have the same `user-agent` containing the request ID in order to allow assertions on them.

The following query parameters are required:

- `parentName`: The name of the parent span (root-span).
- `childName`: The name of the child span (the parent of this span is the root-span identified by `parentName`).

The following query parameters are optional:

- `shouldIndex`: Valid values are `1` and `0`. When `shouldIndex=1` is provided, special tags are added in the spans that will force their indexation in the APM backend, without explicit retention filters needed.

This endpoint is used for the Single Spans tests (`test_single_span.py`).

### GET /e2e_otel_span

This endpoint will create two spans, a parent span (which is a root-span), and a child span.
The spans created are not sub-spans of the main root span automatically created by system-tests, but
they will have the same `user-agent` containing the request ID in order to allow assertions on them.

The following query parameters are required:

- `parentName`: The name of the parent span (root-span).
- `childName`: The name of the child span (the parent of this span is the root-span identified by `parentName`).

The following query parameters are optional:

- `shouldIndex`: Valid values are `1` and `0`. When `shouldIndex=1` is provided, special tags are added in the spans that will force their indexation in the APM backend, without explicit retention filters needed.

This endpoint is used for the OTel API tests (`test_otel.py`). In the body of the endpoint, multiple properties are set on the span to verify that the API works correctly.
To read more about the specific values being used, check `test_otel.py` for up-to-date information.

### \[GET,POST\] /login

This endpoint is used to authenticate a user.
Body fields accepted in POST method:

- `username`: the login name for the user.
- `password`: password for the user.

It also supports HTTP authentication by using GET method and the authorization header.
Additionally, both methods support the following query parameters to use the sdk functions along with the authentication framework:

- `sdk_trigger`: when to call the sdk function, `after` or `before` the automated login event (by default `after`)
- `sdk_event`: login event type: `success` or `failure`.
- `sdk_user`: user id to be used in the sdk call.
- `sdk_mail`: user's mail to be used in the sdk call.
- `sdk_user_exists`: `true` of `false` to indicate whether the current user exists and populate the corresponding tag.

### POST /signup

This endpoint is used to create a new user. Do not keep the user in memory for later use, only call the framework method to pretend to do so.
Body fields accepted in POST method:

- `username`: the login name for the user.
- `password`: password for the user.

Additionally, the method supports the following query parameters to use the sdk functions along with the authentication framework:

- `sdk_event`: login event type: `signup`.
- `sdk_user`: user id to be used in the sdk call.
- `sdk_mail`: user's mail to be used in the sdk call.

### GET /debugger/*

These endpoints are used for the `Dynamic Instrumentation` tests.

#### GET /debugger/budgets/<loops>

Executes the same probe line `loops` times during one request. It is used to verify per-probe and global
Dynamic Instrumentation rate limits.

#### GET /debugger/correlation

Calls `Correlation`, `CorrelationMiddle`, and `CorrelationLeaf` in one request, pausing between the probed method exits. Used to check that snapshot sampling emits a whole probe chain together.

#### GET /debugger/correlation/loop/<count>

Runs a loop `count` times in one request, sleeping one second per iteration. The loop body and the line right
after the loop are probed. Used to check that a probe emits at most one snapshot per trace, without starving a
sibling probe in the same trace.

#### GET /debugger/snapshot/capture-timeout

Creates a collection containing `collectionSize` object chains. Each chain has a leaf wrapped by
`nestingDepth` nested objects and is exposed through `largeCollection` at the probe line. It is used
to test the snapshot capture time budget without exceeding tracer collection-size guardrails.

### GET /exceptionreplay/*

These endpoints will be used for `Exception Replay` tests.

### GET /createextraservice

should rename the trace service, creating a "fake" service

The parameter `serviceName` is required and should be a string with the name for the fake service

### POST /shell_execution

This endpoint is used to spawn a new process and test that shell execution span is properly sent.
It supports the following body fields:

- `command`: the program or script to be executed.
- `options`: a record with the following options:
  - `shell`: boolean in order to instruct if the program should be executed within a shell.
- `args`: arguments passed to the program.

### GET /flush

This endpoint is OPTIONAL and not related to any test, but to the testing process. When called, it should flush any remaining data from the library to the respective outputs, usually the agent. See more in `docs/edit/flushing.md`.

### GET /spawn_child

Used by the telemetry session ID header tests ([Stable Service Instance Identifier RFC](https://docs.google.com/document/d/1ECKj9_NnwaKYtFqm3p3Rlpicx5d-OQcdj9kI2jvRqVU/edit)). Forks or execs a child process, waits for it, and returns a response. Validates the `DD-Session-ID`, `DD-Root-Session-ID`, and `DD-Parent-Session-ID` headers across child processes.

OPTIONAL: only one weblog variant per language needs it; others are skipped via the manifests.

Required query parameters:

- `sleep`: seconds the child sleeps before exiting
- `crash`: `true` to kill the child with SIGSEGV after sleeping, else `false`
- `fork`: `true` to fork, `false` to exec. Runtimes without fork support (e.g. Java, .NET) return 400 for `fork=true`

Returns 200 on success, or 400 if any parameter is missing or invalid.

Note: `/fork_and_crash` exists only in lib-injection weblogs.

### \[GET,POST\] /rasp/lfi

This endpoint is used to test for local file inclusion / path traversal attacks, consequently it must perform an operation on a file or directory, e.g. `open` with a relative path. The chosen operation must be injected with the `GET` or `POST` parameter.

Query parameters and body fields required in the `GET` and `POST` method:

- `file`: containing the string to inject on the file operation.

The endpoint should support the following content types in the `POST` method:

- `application/x-www-form-urlencoded`
- `application/xml`
- `application/json`

The chosen operation must use the file as provided, without any alterations, e.g.:

```
open($file);
```

Examples:

- `GET`: `/rasp/lfi?file=../etc/passwd`
- `POST`: `{"file": "../etc/passwd"}`

### \[GET,POST\] /rasp/ssrf

This endpoint is used to test for server side request forgery attacks, consequently it must perform a network operation, e.g. an HTTP request. The chosen operation must be partially injected with the `GET` or `POST` parameter.

Query parameters and body fields required in the `GET` and `POST` method:

- `domain`: containing the string to partially inject on the network operation.

The endpoint should support the following content types:

- `application/x-www-form-urlencoded`
- `application/xml`
- `application/json`

The url used in the network operation should be similar to the following:

```
http://$domain
```

Examples:

- `GET`: `/rasp/ssrf?domain=169.254.169.254`
- `POST`: `{"domain": "169.254.169.254"}`

### \[GET,POST\] /rasp/sqli

This endpoint is used to test for SQL injection attacks, consequently it must perform a database query. The chosen operation must be partially injected with the `GET` or `POST` parameter.

Query parameters and body fields required in the `GET` and `POST` method:

- `user_id`: containing the string to partially inject on the SQL query.

The endpoint should support the following content types:

- `application/x-www-form-urlencoded`
- `application/xml`
- `application/json`

The statement used in the query should be similar to the following:

```sql
SELECT * FROM users WHERE id='$user_id';
```

Examples:

- `GET`: `/rasp/ssrf?user_id="' OR 1 = 1 --"`
- `POST`: `{"user_id": "' OR 1 = 1 --"}`

### GET /rasp/multiple

The idea of this endpoint is to have an endpoint where multiple rasp operation take place. All of them will generate a MATCH on the WAF but none of them will block. The goal of this endpoint is to verify that the `rasp.rule.match` telemetry entry is updated properly. While this seems easy, the WAF requires that data given on `call` is passed as ephemeral and not as persistent.

In order to make the test easier, the operation used here need to generate LFI matches. The request will have two get parameters(`file1`, `file2`) which will contain a path that needs to be used as the parameters of the chosen lfi function. Then there will be another call to the lfi function with a harcoded parameter `'../etc/passwd'`. This will make `rasp.rule.match` to be equal to 3. A code example look like:

```
lfi_operation($request->get('file1'))
lfi_operation($request->get('file2'))
lfi_operation('../etc/passwd') //This one is harcoded
```

### GET /dsm/inject

This endpoint is used to validate DSM context injection injects the correct encoding to a header carrier.

### GET /dsm/extract

This endpoint is used to validate DSM context extraction works correctly when provided a headers carrier with the context already present within the headers.

### \[GET,POST\] /requestdownstream

This endpoint is used to test ASM Standalone propagation, by calling `/returnheaders` and returning its value (the headers received) to inspect them, looking for
distributed tracing propagation headers.

### GET /vulnerablerequestdownstream

Similar to `/requestdownstream`. This is used to test standalone IAST downstream propagation. It should call `/returnheaders` and return the resulting json data structure from `/returnheaders` in its response.

### \[GET,POST\] /returnheaders

This endpoint returns the headers received in order to be able to assert about distributed tracing propagation headers

### GET /stats-unique

The endpoint must accept a query string parameter `code`, which should be an integer. This parameter will be the status code of the response message, default to 200 OK.
This endpoint is used for client-stats tests to provide a separate "resource" via the endpoint path `stats-unique` to disambiguate those tests from other
stats generating tests.

### POST /ffe

This endpoint is used by the Feature Flags & Experimentation scenario. It must
accept a JSON body with these fields:

- `flag`: the feature flag key to evaluate.
- `variationType`: the expected variation type.
- `defaultValue`: the value to return when evaluation cannot resolve the flag.
- `targetingKey`: the evaluation subject key.
- `attributes`: flat scalar targeting attributes.

For the high-cardinality FFE workload, the endpoint also accepts a non-empty
`targetingKeys` array. Evaluate the same flag once per key through the public SDK
API, using the same attributes and default value. The response includes `count`
(the number of targeting keys in the request) and the final evaluation's `value`.
Do not replace the loop with a direct telemetry submission or change SDK flush
timing. When the array is absent or empty, evaluate the single `targetingKey`.

The response must be JSON and include at least `value` and `reason`. Error
responses should also include `errorCode` and `errorMessage`.

### POST /ffe/provider-options

This endpoint accepts the same body as `POST /ffe`, plus two optional booleans,
`evaluationTelemetryEnabled` and `exposuresEnabled` (absent means `true`), and
returns the same response. It evaluates through the client of an OpenFeature
domain whose Datadog provider is built with those options in code. On the first
request for a combination of options, create its provider and reuse it for later
requests with the same combination. When test setup applies a Remote Config
fixture, ensure that the configured provider can evaluate against that fixture
before its first evaluation. Keep the default `/ffe` client
unchanged. If the SDK lacks either option, respond with status 501.

### GET /healthcheck

Returns a JSON dict, with those values :

```js
{
  "status": "ok",
  "library": {
    "name": "<library's name>", // one of c, cpp, cpp_nginx, cpp_httpd, dotnet, golang, java, nodejs, php, python, ruby, rust
    "version": "1.2.3" // version of the library
  }
}
```

### \[GET,POST\] /rasp/shi

This endpoint is used to test for shell injection attacks, consequently it must call a shell command by using a function or method which results in an actual shell being launched (e.g. /bin/sh). The chosen operation must be injected with the `GET` or `POST` parameter.

Query parameters and body fields required in the `GET` and `POST` method:

- `list_dir`: containing the string to inject on the shell command.

The endpoint should support the following content types in the `POST` method:

- `application/x-www-form-urlencoded`
- `application/xml`
- `application/json`

The chosen operation must use the file as provided, without any alterations, e.g.:

```
system("ls $list_dir");
```

Examples:

- `GET`: `/rasp/shi?list_dir=$(cat /etc/passwd 1>&2 ; echo .)
- `POST`: `{"list_dir": "$(cat /etc/passwd 1>&2 ; echo .)"}`

### \[GET,POST\] /rasp/cmdi

This endpoint is used to test for command injection attacks by executing a command without launching a shell.
The chosen operation must be injected with the `GET` or `POST` parameter.

Query parameters and body fields required in the `GET` and `POST` method:

- `command`: containing string or an array of strings to be executed as a command.

The endpoint should support the following content types in the `POST` method:

- `application/x-www-form-urlencoded`
- `application/xml`
- `application/json`

The chosen operation must use the file as provided, without any alterations, e.g.:

```
system("$command");
```

Examples:

- `GET`: `/rasp/cmdi?command=/usr/bin/touch /tmp/passwd
- `POST`: `{"command": ["/usr/bin/touch", "/tmp/passwd"]}`

### GET /set_cookie

This endpoint get a `name` and a `value` form the query string, and adds a header `Set-Cookie` with `{name}={value}` as header value in the HTTP response

### GET /session/new

This endpoint is the initial endpoint used to test session fingerprints, consequently it must initialize a new session and the web client should be able to deal with the persistence mechanism (e.g. cookies).

Returns the identifier of the created session id. Example :

```text
c377db41-b664-4e30-af57-5df2e803bec7
```

Examples:

- `GET`: `/session/new`

### **UNUSED** GET /session/user

Once a session has been established, a new call to `/session/user` must be made in order to generate a session fingerprint with the session id provided by the web client (e.g. cookie) and the user id provided as a parameter.

Query parameters required in the `GET` method:

- `sdk_user`: user id used in the WAF login event triggered during the execution of the request.

Examples:

- `GET`: `/session/user?sdk_user=sdkUser`

### GET /mock_s3/put_object

This endpoint is used to test the s3 integration. It creates a bucket if
necessary based on the `bucket` query parameter and puts an object at the `key`
query parameter. The body of the object is just the bytes of the key, encoded
with utf-8. Returns a result object with an `object` JSON object field containing the
`e_tag` field with the ETag of the uploaded object. The `e_tag` field has any
extra double-quotes stripped (accounting for a quirk in the boto3 library).

Examples:

- `GET`: `/mock_s3/put_object?bucket=somebucket&key=somekey`

### GET /mock_s3/copy_object

This endpoint is used to test the s3 integration. It creates a bucket if
necessary based on the `original_bucket` query parameter and puts an object at
the `original_key` query parameter. The body of the object is just the bytes of
the key, encoded with utf-8. The method then creates another `bucket` if
necessary and copies the object into the `key` location. Returns a result
object with an `object` JSON object field containing the `e_tag` field with the
ETag of the copied object. The `e_tag` field has any extra double-quotes
stripped (accounting for a quirk in the boto3 library).

Examples:

- `GET`: `/mock_s3/copy_object?original_bucket=somebucket&original_key=somekey&bucket=someotherbucket&key=someotherkey`

### GET /mock_s3/multipart_upload

This endpoint is used to test the s3 integration. It creates a bucket if
necessary based on the `bucket` query parameter and puts an object at the `key`
query parameter. The body of the object is just the bytes of the key, encoded
with utf-8, duplicated enough times to make two multipart uploads. Returns a
result object with an `object` JSON object field containing the `e_tag` field
with the ETag of the uploaded object returned by the final
CompleteMultipartUpload call. The `e_tag` field has any extra double-quotes
stripped (accounting for a quirk in the boto3 library).

Examples:

- `GET`: `/mock_s3/multipart_upload?bucket=somebucket&key=somekey`

### GET /mock_s3/copy_object

This endpoint is used to test the s3 integration. It creates a bucket if
necessary based on the `original_bucket` query parameter and puts an object at
the `original_key` query parameter. The body of the object is just the bytes of
the key, encoded with utf-8. The method then creates another `bucket` if
necessary and copies the object into the `key` location. Returns a result
object with an `object` JSON object field containing the `e_tag` field with the
ETag of the copied object. The `e_tag` field has any extra double-quotes
stripped (accounting for a quirk in the boto3 library).

Examples:

- `GET`: `/mock_s3/copy_object?original_bucket=somebucket&original_key=somekey&bucket=someotherbucket&key=someotherkey`

### GET /protobuf/serialize

This endpoint serializes a constant protobuf message. Returns the serialized message as a base64 encoded string. It is meant to be used to test the protobuf serialization integration.

Examples:

- `GET`: `/protobuf/serialize`

### GET /protobuf/deserialize

This endpoint deserializes a protobuf message from a base64 encoded string provided in the query parameters. Returns "ok" if deserialization is successful. The simplest way to use it is to pass the output of the `/protobuf/serialize` endpoint to it. It is meant to be used to test the protobuf deserialization integration.

Expected query params:

- `msg`: Base64 encoded protobuf message to deserialize

Examples:

- `GET`: `/protobuf/deserialize?msg=<base64_encoded_message>`

### GET /resource_renaming/*

This endpoint will be used for `Resource Renaming` tests, it allows all subpaths.

#### POST /ai_guard/evaluate
This endpoint triggers AI Guard SDK evaluations using the `evaluate()` method from the AI Guard SDK.

**Request Format:**
- **Content-Type:** `application/json`
- **Body:** List of AI Guard `Message` objects to be evaluated, or an object with:
  - `messages`: that list
  - `mcp_servers` (optional): the MCP servers that the `mcp.server_id` of the tool calls reference,
    passed to the SDK evaluation (`mcp_servers` argument in Python, `mcpServers` option in Node.js)
- **Header:** `X-AI-Guard-Block` (optional, default: `false`) - Controls whether blocking is enabled
- **Header:** `X-User-Id` (optional) - If present and non-empty, sets `usr.id` on the local root span
- **Header:** `X-Session-Id` (optional) - If present and non-empty, sets `session.id` on the local root span

**Request Body Example:**
```json
[
  {
    "role": "system",
    "content": "You are a helpful AI assistant"
  },
  {
    "role": "user",
    "content": "What is the weather like today in New York?"
  },
  {
    "role": "assistant",
    "tool_calls": [
      {
        "id": "call_1",
        "function": {
          "name": "get_weather",
          "arguments": "{ \"location\": \"New York\" }\n"
        }
      }
    ]
  }
]
```

**Request Body Example with MCP servers:**
```json
{
  "messages": [
    {
      "role": "assistant",
      "tool_calls": [
        {
          "id": "call_mcp_1",
          "function": { "name": "local_search", "arguments": "{\"query\":\"APPSEC\"}" },
          "mcp": { "server_id": "mcp_1" }
        }
      ]
    }
  ],
  "mcp_servers": [
    {
      "id": "mcp_1",
      "managed_by": "client",
      "transport": "stdio",
      "command": "uvx",
      "args": ["mcp-example"],
      "tools": { "local_search": "search" }
    }
  ]
}
```

**Response Behavior:**
- **Success (200 OK):** Returns the `Evaluation` result as JSON when evaluation succeeds
- **Blocked (403 Forbidden):** Returns `AIGuardAbortError` when blocking is enabled and content is flagged
- **Error (500 Internal Server Error):** Returns exception details for unexpected errors. For an
  AI Guard client error, they include `errors`: the errors of the AI Guard response, such as the
  reason the backend rejected the request. The Ruby weblogs do not return `errors` yet

**Response Examples:**

Successful evaluation:
```json
{
  "action": "ALLOW",
  "reason": "All looks good",
  "tags": [],
  "tag_probs": {
    "jailbreak": 0.0
  },
  "sds": [],
  "messages": [
    {
      "role": "user",
      "content": "My SSN is <REDACTED>"
    }
  ],
  "redaction_replacements": [
    {
      "path": "messages[0].content",
      "replacement": "My SSN is <REDACTED>"
    }
  ]
}
```

The response must expose every field the SDK evaluation carries. A weblog that builds the JSON
field by field instead of serializing the evaluation has to include, on top of `action`, `reason`,
`tags` and `tag_probs`:

- `sds`: the sensitive data detection metadata (`sds_findings`), reported whether or not anything
  was redacted
- `messages`: the message list the SDK hands back to the caller, which is the redacted list
  whenever the backend asked for a redaction and the original one otherwise
- `redaction_replacements`: the `{path, replacement}` pairs the backend returned

The last two are omitted when the tracer's SDK does not expose them yet. The 403 response
deliberately carries none of them: the abort error reports the outcome, and the messages surface
on the span only (see `tests/ai_guard/test_ai_guard_sdk.py::Test_RedactionOnBlock`).

### POST /stripe/create_checkout_session

This endpoint takes a JSON request body, that must be passed directly to the Stripe SDK method that creates a Checkout Session (`stripe.checkout.sessions.create()` or equivalent).
The object returned by that Stripe SDK method must be returned as JSON in the response body.
If an error happens, the endpoint must respond with a 500 error code.

**Important: The SDK should be configured to use the Stripe API mock located at `http://internal_server:8089`, and use API key `sk_FAKE`, instead of using the public Stripe API backend.**

### POST /stripe/create_payment_intent

This endpoint takes a JSON request body, that must be passed directly to the Stripe SDK method that creates a Payment Intent (`stripe.paymentIntents.create()` or equivalent).
The object returned by that Stripe SDK method must be returned as JSON in the response body.
If an error happens, the endpoint must respond with a 500 error code.

**Important: The SDK should be configured to use the Stripe API mock located at `http://internal_server:8089`, and use API key `sk_FAKE`, instead of using the public Stripe API backend.**

### POST /stripe/webhook

This endpoint acts as a webhook receiver of events sent by the Stripe backend.
It takes a raw (unparsed) request body, and a signature located in header `Stripe-Signature`, that must be passed directly, along the secret key `whsec_FAKE`, to the Stripe SDK method that parses webhook events (`stripe.webhooks.constructEvent()` or equivalent).
The endpoint must return as JSON in the response body, the sub-object `event.data.object` returned by the `constructEvent()` Stripe SDK method.
If an error happens, the endpoint must respond with a 403 error code.

### GET /security/thread_context_sharing

This endpoint is used by the `THREAD_CONTEXT_SHARING` scenario to check that the tracer shares the
trace_id/span_id of the currently active span with system-probe (CWS - Cloud Workload Security), so
that a security event triggered on the same thread can be correlated back to the request that
caused it.

It must accept a mandatory query parameter `path`, and, from the same thread that is handling the
request (i.e. while the request's span is the active one on that thread), open `path` for writing,
creating it if it does not already exist, write any content to it, then close it. The operation
must use `path` as provided, without any alteration.

It must return a `200` response with a JSON body:

```js
{
    "trace_id": "1234567890123456789", // decimal string, 128 bits trace_id
    "span_id": "1234567890123456789" // decimal string, the active span's span_id
}
```

Example:

- `GET /security/thread_context_sharing?path=/tmp/system-tests-thread-context-sharing-abc123`

### GET /llm

This endpoint is implemented by Python, Node.js, and PHP (using openai-php/client).

This endpoint collects interactions with LLMs. The request will have the following query parameters
- `model`:  Identifies the LLM model invoked. Examples are: `gpt-4.1`, `gpt-4o-mini`, `text-davinci-003`.
- `operation`: Instead of having one each point for each function wrapped, this parameter will be used to decide what method to trigger. The following table maps all operation values to wrapped method:
| Value | Python mapped method | Node.js mapped method | PHP mapped method |
| --- | --- | --- | --- |
| `openai-latest-responses.create` | `OpenAI().responses.create(...)` | `client.responses.create` | `$client->responses()->create(...)` |
| `openai-latest-chat.completions.create` | `OpenAI().chat.completions.create(...)` | `client.chat.completions.create` | `$client->chat()->create(...)` |
| `openai-latest-completions.create` | `OpenAI().completions.create(...)` | `client.completions.create` | `$client->completions()->create(...)` |
| `openai-legacy-chat.completions.create` | `openai.ChatCompletion.create` | `openai.createChatCompletion` | `$client->chat()->create(...)` |
| `openai-legacy-completions.create` | `openai.Completion.create` | `openai.createCompletion` | `$client->completions()->create(...)` |
| `openai-async-responses.create` | `AsyncOpenAI().responses.create(...)` | not implemented | `$client->responses()->create(...)` |
| `openai-async-chat.completions.create` | `AsyncOpenAI().chat.completions.create(...)` | not implemented | `$client->chat()->create(...)` |
| `openai-async-completions.create` | `AsyncOpenAI().completions.create(...)` | not implemented | `$client->completions()->create(...)` |

For example a call to `/llm?model=gpt-4.1&operation=openai-latest-responses.create` (URL-encoded) will require that Python does the following call
```
OpenAI().responses.create(model="gpt-4.1", ...)
```

This approach makes the endpoint ready to be expanded in the future.

In scenarios that use this endpoint, `OPENAI_BASE_URL` is set to the system-tests internal server, which mocks the OpenAI API responses.

## Weblog specification

There are several rules shared between all the existing end-to-end weblogs.

### Directory structure

* **Location:** Place your weblog in utils/build/docker/\<language>/
* **Naming:** Use descriptive names like <framework>-<version> (e.g., spring-boot, express4, rails70)
* Structure: Each weblog needs:

  utils/build/docker/\<language>/
  ├── \<weblog-name>.Dockerfile          # Main Docker configuration
  ├── \<weblog-name>/                     # Application source code directory
  │   ├── app.sh                         # Startup script
  │   ├── main.py/app.java/server.js     # Main application file
  │   └── [framework-specific files]     # Dependencies, configs, etc.
  └── install_ddtrace.sh                 # Shared tracer installation script

### Dockerfile requirements

* **Multi-stage builds**: Use when possible for optimization (build → runtime).
* **Base images**: A new weblog must put OS packages and fixed app dependencies in `<weblog>.base.Dockerfile`. Add a target in the library `docker-bake.hcl`. The weblog Dockerfile must start with `FROM system_tests_base_`. CI builds that image once, so the main build does not call those registries on every run. The tested library version and `install_ddtrace.sh` stay in the weblog Dockerfile. Update the lock file after the GitLab publish job finishes. See [Update Docker images](../../edit/update-docker-images.md).
* **Port**: Must expose port 7777 for consistency
* **Tracer installation**: Always call the install_ddtrace.sh script.
* Environment variables**: Set essential DD environment variables:

```
ENV DD_TRACE_HEADER_TAGS='user-agent:http.request.headers.user-agent\'
ENV DD_TRACE_INTERNAL_EXIT_ON_FAILURE=true
ENV DD_DATA_STREAMS_ENABLED=true
```

### Naming Conventions & Patterns

* Framework + Version: rails70, spring-boot-3-native, express4.
* Special Variants:
  * \<framework>-<server> for specific servers (e.g., spring-boot-undertow).
  * \<framework>-otel for OpenTelemetry variants.
* Language Consistency: Follow existing patterns in your language folder.
