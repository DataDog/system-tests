//! Tonic gRPC span creation and trace context propagation through gRPC metadata.

use opentelemetry::{
    global,
    trace::{SpanKind, Status, TraceContextExt, Tracer},
    Context, KeyValue,
};
use opentelemetry_http::{HeaderExtractor, HeaderInjector};
use tonic::metadata::MetadataMap;

use super::dd_tags;

/// Starts the inbound gRPC server span, parented to the trace context extracted
/// from the request metadata, and returns a `Context` holding it.
pub fn start_server_span(metadata: &MetadataMap, service: &str, method: &str) -> Context {
    let parent_cx = global::get_text_map_propagator(|propagator| {
        propagator.extract(&HeaderExtractor(metadata.as_ref()))
    });
    start_span(&parent_cx, SpanKind::Server, service, method)
}

/// Starts an outgoing gRPC client span as a child of the current `Context`,
/// injects its trace context into `metadata`, and returns a `Context` holding it.
pub fn start_client_span(metadata: &mut MetadataMap, service: &str, method: &str) -> Context {
    let cx = start_span(&Context::current(), SpanKind::Client, service, method);
    global::get_text_map_propagator(|propagator| {
        propagator.inject_context(&cx, &mut HeaderInjector(metadata.as_mut()));
    });
    cx
}

/// Records the gRPC status code of `result` on the span and ends it.
pub fn end_span<T>(cx: &Context, result: Result<&T, &tonic::Status>) {
    let code = result.map_or_else(tonic::Status::code, |_| tonic::Code::Ok);
    let span = cx.span();
    span.set_attribute(KeyValue::new("rpc.grpc.status_code", code as i64));
    if code != tonic::Code::Ok {
        span.set_status(Status::Error {
            description: format!("gRPC {code:?}").into(),
        });
    }
    span.end();
}

fn start_span(parent_cx: &Context, kind: SpanKind, service: &str, method: &str) -> Context {
    let mut attributes = vec![
        KeyValue::new("rpc.system", "grpc"),
        KeyValue::new("rpc.service", service.to_owned()),
        KeyValue::new("rpc.method", method.to_owned()),
    ];
    attributes.extend(dd_tags());

    let tracer = global::tracer("weblog");
    let span = tracer
        .span_builder(format!("{service}/{method}"))
        .with_kind(kind)
        .with_attributes(attributes)
        .start_with_context(&tracer, parent_cx);
    parent_cx.with_span(span)
}
