use std::{
    collections::HashMap,
    net::SocketAddr,
    time::{Duration, SystemTime},
};

use axum::{
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, options, post},
    Json, Router,
};
use opentelemetry::{
    baggage::BaggageExt,
    context::FutureExt,
    global,
    propagation::TextMapPropagator,
    trace::{Span, SpanKind, Status, TraceContextExt, Tracer},
    Context, KeyValue,
};
use opentelemetry_http::{HeaderExtractor, HeaderInjector};
use opentelemetry_sdk::trace::SdkTracerProvider;
use reqwest_middleware::ClientBuilder;
use serde::Deserialize;
use tracing_opentelemetry::OpenTelemetrySpanExt;

use integration::DatadogClientSpanBackend;

mod integration;

const VERSION_FILE: &str = "/binaries/SYSTEM_TESTS_LIBRARY_VERSION";
const DOWNSTREAM_RETURN_HEADERS_URL: &str = "http://localhost:7777/returnheaders";
const DOWNSTREAM_ROOT_URL: &str = "http://localhost:7777/";
const CHILD_SLEEP_ENV: &str = "DD_SYSTEM_TEST_CHILD_SLEEP";
const CHILD_CRASH_ENV: &str = "DD_SYSTEM_TEST_CHILD_CRASH";

#[derive(Clone)]
struct AppState {
    tracer_provider: SdkTracerProvider,
    downstream_url: String,
}

#[derive(Deserialize)]
struct StatusQuery {
    code: u16,
}

#[derive(Deserialize)]
struct ReadFileQuery {
    file: String,
}

#[derive(Deserialize)]
struct LogLibraryQuery {
    msg: Option<String>,
    level: Option<String>,
}

#[derive(Deserialize)]
struct SpawnChildQuery {
    sleep: u64,
    crash: bool,
    fork: bool,
}

#[derive(Deserialize)]
struct BaggageApiQuery {
    url: String,
    /// Comma-separated `key=value` pairs to set.
    baggage_set: Option<String>,
    /// Comma-separated keys to remove.
    baggage_remove: Option<String>,
}

#[derive(Deserialize)]
struct ManualKeepDropQuery {
    decision: Option<String>,
}

#[derive(Deserialize)]
struct SpansQuery {
    repeats: Option<String>,
    garbage: Option<String>,
}

#[derive(Deserialize)]
struct StatsUniqueQuery {
    code: Option<String>,
}

#[derive(Deserialize)]
struct E2eSpanQuery {
    #[serde(rename = "parentName")]
    parent_name: Option<String>,
    #[serde(rename = "childName")]
    child_name: Option<String>,
    #[serde(rename = "shouldIndex")]
    should_index: Option<String>,
}

#[tokio::main]
async fn main() {
    if let Ok(sleep) = std::env::var(CHILD_SLEEP_ENV) {
        run_as_child(&sleep);
    }

    let tracer_provider = integration::install_datadog_tracing();

    let app = app(AppState {
        tracer_provider: tracer_provider.clone(),
        downstream_url: DOWNSTREAM_RETURN_HEADERS_URL.to_owned(),
    })
    .into_make_service_with_connect_info::<SocketAddr>();

    let listener = tokio::net::TcpListener::bind("0.0.0.0:7777").await.unwrap();
    println!("Listening on port 7777");
    axum::serve(listener, app).await.unwrap();

    tracer_provider.shutdown().unwrap();
}

/// Child mode for `/spawn_child`: start the tracer (so it emits its own telemetry),
/// sleep, stop it, then exit or crash.
fn run_as_child(sleep: &str) -> ! {
    let tracer_provider = integration::install_datadog_tracing();
    std::thread::sleep(Duration::from_secs(sleep.parse().unwrap_or(0)));
    let _ = tracer_provider.shutdown();

    if std::env::var(CHILD_CRASH_ENV).is_ok_and(|crash| crash == "true") {
        std::process::abort();
    }
    std::process::exit(0);
}

fn app(state: AppState) -> Router {
    let router = Router::new()
        .route("/", get(index))
        .route("/", post(index))
        .route("/", options(index))
        // Basic info endpoints
        .route("/healthcheck", get(healthcheck))
        .route("/headers", get(headers))
        .route("/status", get(status))
        .route("/read_file", get(read_file))
        .route("/spans", get(spans))
        .route("/stats-unique", get(stats_unique))
        .route("/params/{value}", get(params))
        .route("/sample_rate_route/{i}", get(sample_rate_route))
        .route("/flush", get(flush))
        .route("/createextraservice", get(create_extra_service))
        .route("/e2e_otel_span", get(e2e_otel_span))
        .route("/e2e_single_span", get(e2e_single_span))
        .route(
            "/otel_drop_in_default_propagator_extract",
            get(otel_drop_in_default_propagator_extract),
        )
        .route(
            "/otel_drop_in_default_propagator_inject",
            get(otel_drop_in_default_propagator_inject),
        )
        .route(
            "/returnheaders",
            get(header_map_to_json).post(header_map_to_json),
        )
        .route(
            "/requestdownstream",
            get(request_downstream).post(request_downstream),
        )
        .route("/rasp/sqli", get(rasp_sqli))
        .route("/make_distant_call", get(make_distant_call))
        .route(
            "/otel_drop_in_baggage_api_otel",
            get(otel_drop_in_baggage_api),
        )
        .route(
            "/otel_drop_in_extract_and_make_distant_call",
            get(otel_drop_in_extract_and_make_distant_call),
        )
        .route("/trace/manual_keep_drop", get(trace_manual_keep_drop))
        .route("/spawn_child", get(spawn_child))
        .route("/load_dependency", get(load_dependency))
        .route("/log/library", get(log_library))
        .route("/add_event", get(add_event))
        .with_state(state);
    integration::install_middleware(router)
}

// ─── Basic endpoints ─────────────────────────────────────────────────────────

async fn healthcheck() -> Json<serde_json::Value> {
    let version = std::fs::read_to_string(VERSION_FILE).unwrap_or_else(|_| "unknown".to_string());
    let version = version.trim().to_string();
    Json(serde_json::json!({
        "status": "ok",
        "library": {
            "name": "rust",
            "version": version,
        }
    }))
}

/// Rust links dependencies statically, so there is nothing to load: the tracer reports them all,
/// `axum` included, once it starts.
async fn load_dependency() -> StatusCode {
    StatusCode::OK
}

async fn index() -> Response {
    (
        StatusCode::OK,
        [
            (axum::http::header::CONTENT_TYPE, "text/plain"),
            (axum::http::header::CONTENT_LENGTH, "13"),
        ],
        "Hello world!\n",
    )
        .into_response()
}

async fn status(Query(query): Query<StatusQuery>) -> StatusCode {
    StatusCode::from_u16(query.code).unwrap_or(StatusCode::BAD_REQUEST)
}

async fn read_file(Query(query): Query<ReadFileQuery>) -> Response {
    match std::fs::read_to_string(&query.file) {
        Ok(content) => content.into_response(),
        Err(err) => (StatusCode::INTERNAL_SERVER_ERROR, err.to_string()).into_response(),
    }
}

async fn headers() -> Response {
    (
        StatusCode::OK,
        [
            (axum::http::header::CONTENT_TYPE, "text"),
            (axum::http::header::CONTENT_LANGUAGE, "en-US"),
            (axum::http::header::CONTENT_LENGTH, "15"),
        ],
        "Hello headers!\n",
    )
        .into_response()
}

async fn spans(Query(query): Query<SpansQuery>) -> Response {
    let repeats = match parse_nonnegative(query.repeats.as_deref()) {
        Ok(value) => value,
        Err(status) => return status.into_response(),
    };
    let garbage = match parse_nonnegative(query.garbage.as_deref()) {
        Ok(value) => value,
        Err(status) => return status.into_response(),
    };

    generate_spans(&global::tracer("weblog"), repeats, garbage);
    format!("Generated {repeats} spans with {garbage} garbage tags\n").into_response()
}

fn parse_nonnegative(value: Option<&str>) -> Result<usize, StatusCode> {
    value.map_or(Ok(0), |value| {
        value.parse().map_err(|_| StatusCode::BAD_REQUEST)
    })
}

fn generate_spans<T: Tracer>(tracer: &T, repeats: usize, garbage: usize) {
    for index in 0..repeats {
        let mut span = tracer.start(format!("repeat-{index}"));
        for tag_index in 0..garbage {
            span.set_attribute(KeyValue::new(
                format!("garbage-{tag_index}"),
                tag_index.to_string(),
            ));
        }
        span.end();
    }
}

async fn stats_unique(Query(query): Query<StatsUniqueQuery>) -> StatusCode {
    query
        .code
        .map_or(Ok(StatusCode::OK), |code| {
            code.parse()
                .ok()
                .and_then(|code| StatusCode::from_u16(code).ok())
                .ok_or(StatusCode::BAD_REQUEST)
        })
        .unwrap_or(StatusCode::BAD_REQUEST)
}

async fn params(Path(_value): Path<String>) -> StatusCode {
    StatusCode::OK
}

async fn sample_rate_route(Path(_i): Path<String>) -> StatusCode {
    StatusCode::OK
}

async fn flush(State(state): State<AppState>) -> StatusCode {
    state
        .tracer_provider
        .force_flush()
        .map_or(StatusCode::INTERNAL_SERVER_ERROR, |_| StatusCode::OK)
}

async fn create_extra_service(Query(query): Query<HashMap<String, String>>) -> StatusCode {
    let Some(service_name) = query.get("serviceName") else {
        return StatusCode::BAD_REQUEST;
    };

    Context::current()
        .span()
        .set_attribute(KeyValue::new("service.name", service_name.clone()));
    StatusCode::OK
}

async fn e2e_otel_span(
    State(state): State<AppState>,
    headers: HeaderMap,
    Query(query): Query<E2eSpanQuery>,
) -> StatusCode {
    let Some(parent_name) = query.parent_name else {
        return StatusCode::BAD_REQUEST;
    };
    let Some(child_name) = query.child_name else {
        return StatusCode::BAD_REQUEST;
    };

    let user_agent = user_agent(&headers);
    create_e2e_otel_spans(
        &global::tracer("system-tests"),
        &parent_name,
        &child_name,
        &user_agent,
        query.should_index.as_deref() == Some("1"),
    );
    flush_provider(&state.tracer_provider)
}

fn create_e2e_otel_spans<T: Tracer>(
    tracer: &T,
    parent_name: &str,
    child_name: &str,
    user_agent: &str,
    should_index: bool,
) where
    T::Span: Send + Sync + 'static,
{
    let start = SystemTime::now();
    let mut parent = tracer
        .span_builder(parent_name.to_owned())
        .with_kind(SpanKind::Internal)
        .with_attributes(e2e_span_attributes(
            parent_name,
            user_agent,
            should_index,
            true,
        ))
        .start_with_context(tracer, &Context::new());
    parent.set_status(Status::Error {
        description: "testing_end_span_options".into(),
    });

    let parent_context = Context::new().with_span(parent);
    let mut child = tracer
        .span_builder(child_name.to_owned())
        .with_kind(SpanKind::Internal)
        .with_start_time(start)
        .with_attributes(e2e_span_attributes(
            child_name,
            user_agent,
            should_index,
            false,
        ))
        .start_with_context(tracer, &parent_context);
    child.end_with_timestamp(start + Duration::from_secs(1));
    parent_context.span().end();
}

fn e2e_span_attributes(
    resource_name: &str,
    user_agent: &str,
    should_index: bool,
    is_parent: bool,
) -> Vec<KeyValue> {
    let mut attributes = vec![
        KeyValue::new("resource.name", resource_name.to_owned()),
        KeyValue::new("http.useragent", user_agent.to_owned()),
    ];
    if is_parent {
        attributes.push(KeyValue::new("attributes", "values"));
    }
    if should_index {
        attributes.push(KeyValue::new("_dd.filter.kept", 1i64));
        attributes.push(KeyValue::new("_dd.filter.id", "system_tests_e2e"));
    }
    attributes
}

async fn e2e_single_span(
    State(state): State<AppState>,
    headers: HeaderMap,
    Query(query): Query<E2eSpanQuery>,
) -> StatusCode {
    let Some(parent_name) = query.parent_name else {
        return StatusCode::BAD_REQUEST;
    };
    let Some(child_name) = query.child_name else {
        return StatusCode::BAD_REQUEST;
    };

    create_e2e_single_spans(
        &parent_name,
        &child_name,
        &user_agent(&headers),
        query.should_index.as_deref() == Some("1"),
    );
    flush_provider(&state.tracer_provider)
}

fn create_e2e_single_spans(
    parent_name: &str,
    child_name: &str,
    user_agent: &str,
    should_index: bool,
) {
    let parent = tracing::info_span!(
        parent: None,
        "e2e_single_span",
        otel.name = parent_name,
        otel.kind = "internal"
    );
    parent.set_attribute("http.useragent", user_agent.to_owned());
    if should_index {
        parent.set_attribute("_dd.filter.kept", 1i64);
        parent.set_attribute("_dd.filter.id", "system_tests_e2e");
    }

    let child = tracing::info_span!(
        parent: &parent,
        "e2e_single_span",
        otel.name = child_name,
        otel.kind = "internal"
    );
    child.set_attribute("http.useragent", user_agent.to_owned());
    if should_index {
        child.set_attribute("_dd.filter.kept", 1i64);
        child.set_attribute("_dd.filter.id", "system_tests_e2e");
    }

    drop(child);
    drop(parent);
}

fn flush_provider(provider: &SdkTracerProvider) -> StatusCode {
    provider
        .force_flush()
        .map_or(StatusCode::INTERNAL_SERVER_ERROR, |_| StatusCode::OK)
}

fn user_agent(headers: &HeaderMap) -> String {
    headers
        .get(axum::http::header::USER_AGENT)
        .and_then(|header| header.to_str().ok())
        .unwrap_or_default()
        .to_owned()
}

async fn otel_drop_in_default_propagator_extract(headers: HeaderMap) -> Json<serde_json::Value> {
    global::get_text_map_propagator(|propagator| {
        Json(extract_propagator_context(propagator, &headers))
    })
}

fn extract_propagator_context(
    propagator: &dyn TextMapPropagator,
    headers: &HeaderMap,
) -> serde_json::Value {
    let context = propagator.extract(&HeaderExtractor(headers));
    let span = context.span();
    let span_context = span.span_context();
    let trace_id = u64::from_be_bytes(span_context.trace_id().to_bytes()[8..].try_into().unwrap());
    let span_id = u64::from_be_bytes(span_context.span_id().to_bytes());

    serde_json::json!({
        "trace_id": trace_id,
        "span_id": span_id,
        "tracestate": span_context.trace_state().header(),
        "baggage": context.baggage().to_string(),
    })
}

async fn otel_drop_in_default_propagator_inject() -> Json<HashMap<String, String>> {
    global::get_text_map_propagator(|propagator| {
        Json(inject_propagator_context(propagator, &Context::current()))
    })
}

fn inject_propagator_context(
    propagator: &dyn TextMapPropagator,
    context: &Context,
) -> HashMap<String, String> {
    let mut headers = HeaderMap::new();
    propagator.inject_context(context, &mut HeaderInjector(&mut headers));
    header_map_to_string_map(&headers)
}

fn header_map_to_string_map(headers: &HeaderMap) -> HashMap<String, String> {
    headers
        .iter()
        .filter_map(|(name, value)| {
            value
                .to_str()
                .ok()
                .map(|value| (name.as_str().to_owned(), value.to_owned()))
        })
        .collect()
}

async fn header_map_to_json(headers: HeaderMap) -> Json<HashMap<String, String>> {
    Json(header_map_to_string_map(&headers))
}

async fn request_downstream(State(state): State<AppState>, method: Method) -> Response {
    let client = ClientBuilder::new(reqwest::Client::new())
        .with(DatadogClientSpanBackend)
        .build();

    let response = client.request(method, &state.downstream_url).send().await;

    let result = async {
        let response = response.map_err(|e| format!("requestdownstream failed: {e}"))?;
        if !response.status().is_success() {
            return Err(format!(
                "requestdownstream received a downstream error: status={}",
                response.status()
            ));
        }
        let body = response.bytes().await.map_err(|e| {
            format!("requestdownstream could not read the downstream response: {e}")
        })?;
        serde_json::from_slice::<serde_json::Value>(&body)
            .map_err(|e| format!("requestdownstream received a non-JSON response: {e}"))
    }
    .await;

    match result {
        Ok(body) => Json(body).into_response(),
        Err(error) => {
            tracing::warn!("{error}");
            StatusCode::INTERNAL_SERVER_ERROR.into_response()
        }
    }
}

/// Emit a SQL client span with a raw (unobfuscated) statement so that the tracer
/// exercises its client-side stats obfuscation. Distinct `user_id` values produce
/// distinct raw resources that all normalise to `SELECT * FROM users WHERE id = ?`
/// once obfuscated.
async fn rasp_sqli(Query(params): Query<HashMap<String, String>>) -> Response {
    let user_id = params.get("user_id").cloned().unwrap_or_default();
    let statement = format!("SELECT * FROM users WHERE id = '{user_id}'");

    let mut attributes = e2e_span_attributes(&statement, "", false, true);
    attributes.push(KeyValue::new("db.system", "sqlite"));

    let mut span = global::tracer("weblog")
        .span_builder("sqlite.query")
        .with_kind(SpanKind::Client)
        .with_attributes(attributes)
        .start_with_context(&global::tracer("weblog"), &Context::new());
    span.end();

    StatusCode::OK.into_response()
}

// ─── External request endpoints ─────────────────────────────────────────────

/// Manual sampling decision requested through the manual_keep_drop endpoint
enum SamplingDecision {
    Keep,
    Drop,
}

/// Applies a manual sampling decision to the current trace through the Datadog
/// sampling-decision API when the installed datadog-opentelemetry provides it
/// (`manual-sampling` feature, enabled by install_ddtrace.sh). Falls back to
/// the `manual.keep`/`manual.drop` span attributes, which older tracers
/// ignore, so the same sources build against both old and new
/// datadog-opentelemetry.
fn apply_manual_sampling_decision(decision: SamplingDecision) {
    let context = Context::current();
    let span = context.span();
    #[cfg(feature = "manual-sampling")]
    {
        let decision = match decision {
            SamplingDecision::Keep => datadog_telemetry_api::SamplingDecision::Keep,
            SamplingDecision::Drop => datadog_telemetry_api::SamplingDecision::Drop,
        };
        datadog_telemetry_api::set_sampling_decision(span.span_context(), decision);
    }
    #[cfg(not(feature = "manual-sampling"))]
    {
        let tag = match decision {
            SamplingDecision::Keep => "manual.keep",
            SamplingDecision::Drop => "manual.drop",
        };
        span.set_attribute(KeyValue::new(tag, true));
    }
}

/// Forces the sampling decision of the trace the request belongs to, then calls downstream so that
/// tests can assert on the sampling decision that gets propagated.
async fn trace_manual_keep_drop(Query(query): Query<ManualKeepDropQuery>) -> Response {
    let decision = match query.decision.as_deref() {
        Some("keep") => SamplingDecision::Keep,
        Some("drop") => SamplingDecision::Drop,
        _ => {
            return (StatusCode::BAD_REQUEST, "decision must be keep or drop").into_response();
        }
    };

    apply_manual_sampling_decision(decision);

    distant_call(DOWNSTREAM_ROOT_URL).await
}

async fn make_distant_call(Query(params): Query<HashMap<String, String>>) -> Response {
    let url = params.get("url").cloned().unwrap_or_default();
    let method = params
        .get("method")
        .and_then(|m| Method::from_bytes(m.as_bytes()).ok())
        .unwrap_or(Method::GET);
    distant_call_with_method(&url, method).await
}

/// Updates the incoming baggage through the OTel API, then makes a distant call so the
/// test can check the propagated `baggage` header.
async fn otel_drop_in_baggage_api(Query(query): Query<BaggageApiQuery>) -> Response {
    let cx = Context::current();

    // `Baggage` isn't `Clone`; copy the incoming entries before editing them.
    let mut baggage = opentelemetry::baggage::Baggage::new();
    for (key, (value, metadata)) in cx.baggage().iter() {
        let _ = baggage.insert_with_metadata(key.clone(), value.clone(), metadata.clone());
    }
    for pair in query.baggage_set.as_deref().unwrap_or_default().split(',') {
        if let Some((key, value)) = pair.split_once('=') {
            let _ = baggage.insert(key.trim().to_string(), value.trim().to_string());
        }
    }
    for key in query
        .baggage_remove
        .as_deref()
        .unwrap_or_default()
        .split(',')
    {
        let _ = baggage.remove(key.trim());
    }

    distant_call(&query.url)
        .with_context(cx.with_baggage(baggage))
        .await
}

/// Starts a trace from the incoming headers through the OTel extraction API (rather than
/// the server layer), then makes a distant call under that span.
async fn otel_drop_in_extract_and_make_distant_call(
    headers: HeaderMap,
    Query(params): Query<HashMap<String, String>>,
) -> Response {
    let url = params.get("url").cloned().unwrap_or_default();
    // Extract onto an empty context so the server span doesn't become the parent.
    let parent_cx = global::get_text_map_propagator(|propagator| {
        propagator.extract_with_context(&Context::new(), &HeaderExtractor(&headers))
    });
    let span = global::tracer("system-tests")
        .span_builder("otel_extract_distant_call")
        .with_kind(SpanKind::Server)
        .start_with_context(&global::tracer("system-tests"), &parent_cx);
    let cx = parent_cx.with_span(span);

    let response = distant_call(&url).with_context(cx.clone()).await;
    cx.span().end();
    response
}

/// Re-executes this binary in child mode. The tracer passes its session IDs to the child
/// through the environment. Forking isn't supported: it isn't safe with a tokio runtime.
async fn spawn_child(Query(query): Query<SpawnChildQuery>) -> Response {
    if query.fork {
        return (StatusCode::BAD_REQUEST, "fork not supported").into_response();
    }

    let exe = match std::env::current_exe() {
        Ok(exe) => exe,
        Err(err) => return (StatusCode::INTERNAL_SERVER_ERROR, err.to_string()).into_response(),
    };
    let status = tokio::process::Command::new(exe)
        .env(CHILD_SLEEP_ENV, query.sleep.to_string())
        .env(CHILD_CRASH_ENV, query.crash.to_string())
        .status()
        .await;

    match status {
        Ok(status) => format!(
            "Child process exited with status {}",
            status.code().unwrap_or(-1)
        )
        .into_response(),
        Err(err) => (StatusCode::INTERNAL_SERVER_ERROR, err.to_string()).into_response(),
    }
}

/// Logs `msg` through `tracing`, printed as plain text on stdout.
async fn log_library(Query(query): Query<LogLibraryQuery>) -> &'static str {
    let msg = query.msg.as_deref().unwrap_or("msg");
    match query.level.as_deref() {
        Some("warn") => tracing::warn!(target: integration::LIBRARY_LOG_TARGET, "{msg}"),
        Some("error") => tracing::error!(target: integration::LIBRARY_LOG_TARGET, "{msg}"),
        Some("debug") => tracing::debug!(target: integration::LIBRARY_LOG_TARGET, "{msg}"),
        _ => tracing::info!(target: integration::LIBRARY_LOG_TARGET, "{msg}"),
    }
    "ok"
}

/// Adds a span event to the request's server span.
async fn add_event() -> &'static str {
    Context::current().span().add_event(
        "span.event",
        vec![KeyValue::new("string", "value"), KeyValue::new("int", 1i64)],
    );
    "[Event added]"
}

async fn distant_call(url: &str) -> Response {
    distant_call_with_method(url, Method::GET).await
}

async fn distant_call_with_method(url: &str, method: Method) -> Response {
    let capture_request_headers = integration::CaptureRequestHeaders::new();
    let client = ClientBuilder::new(reqwest::Client::new())
        .with(DatadogClientSpanBackend)
        .with(capture_request_headers.clone())
        .build();

    let resp = client.request(method, url).send().await;

    match resp {
        Ok(r) => {
            let status = r.status().as_u16();
            let request_headers = capture_request_headers.take_headers();
            let response_headers = integration::header_map_to_string_map(r.headers());
            Json(serde_json::json!({
                "url": url,
                "status_code": status,
                "request_headers": request_headers,
                "response_headers": response_headers
            }))
            .into_response()
        }
        Err(e) => {
            tracing::warn!("make_distant_call failed: {e}");
            StatusCode::INTERNAL_SERVER_ERROR.into_response()
        }
    }
}
