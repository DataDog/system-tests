use std::{collections::HashMap, time::Duration};

use axum::{
    extract::Query,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use opentelemetry::context::FutureExt;
use prost_types::{value::Kind, Value};
use reqwest_middleware::ClientBuilder;
use serde::{Deserialize, Serialize};
use tonic::{
    codegen::BoxStream,
    metadata::{KeyAndValueRef, MetadataMap},
    transport::{Channel, Server},
    Request, Status, Streaming,
};

use crate::integration::{self, DatadogClientSpanBackend};

mod pb {
    tonic::include_proto!("weblog");
}

use pb::{
    weblog_client::WeblogClient,
    weblog_server::{Weblog, WeblogServer},
};

const GRPC_PORT: u16 = 7778;
const DEFAULT_TARGET: &str = "127.0.0.1:7778";
const SERVICE_NAME: &str = "weblog.Weblog";
const CONTEXT_PROPAGATION_ACTION: &str = "context_propagation";
const TIMEOUT: Duration = Duration::from_secs(10);

#[derive(Serialize, Deserialize)]
struct PropagationRequest {
    action: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    downstream_url: Option<String>,
}

pub async fn serve() {
    let addr = ([0, 0, 0, 0], GRPC_PORT).into();
    println!("gRPC listening on port {GRPC_PORT}");
    if let Err(err) = Server::builder()
        .add_service(WeblogServer::new(WeblogService))
        .serve(addr)
        .await
    {
        eprintln!("gRPC server failed: {err}");
    }
}

/// `GET /grpc/call`: makes a traced unary call to `weblog.Weblog/Unary` asking the
/// server to report the metadata it received, and returns the server's JSON reply.
pub async fn grpc_call(Query(params): Query<HashMap<String, String>>) -> Response {
    let target = params
        .get("target")
        .filter(|t| !t.is_empty())
        .map_or(DEFAULT_TARGET, String::as_str);
    let payload = PropagationRequest {
        action: CONTEXT_PROPAGATION_ACTION.to_owned(),
        downstream_url: params
            .get("downstream_url")
            .filter(|u| !u.is_empty())
            .cloned(),
    };

    match call_unary(target, &payload).await {
        Ok(body) => (
            StatusCode::OK,
            [(axum::http::header::CONTENT_TYPE, "application/json")],
            body,
        )
            .into_response(),
        Err(err) => (StatusCode::INTERNAL_SERVER_ERROR, err).into_response(),
    }
}

async fn call_unary(target: &str, payload: &PropagationRequest) -> Result<String, String> {
    let channel = Channel::from_shared(format!("http://{target}"))
        .map_err(|e| format!("invalid gRPC target {target}: {e}"))?
        .timeout(TIMEOUT)
        .connect()
        .await
        .map_err(|e| format!("could not connect to {target}: {e}"))?;
    let body = serde_json::to_string(payload).map_err(|e| e.to_string())?;

    let mut request = Request::new(string_value(body));
    let cx = integration::start_grpc_client_span(request.metadata_mut(), SERVICE_NAME, "Unary");
    let result = WeblogClient::new(channel)
        .unary(request)
        .with_context(cx.clone())
        .await;
    integration::end_grpc_span(&cx, result.as_ref());

    let response = result.map_err(|status| format!("gRPC Unary failed: {status}"))?;
    match response.into_inner().kind {
        Some(Kind::StringValue(value)) => Ok(value),
        other => Err(format!("unexpected gRPC Unary response: {other:?}")),
    }
}

struct WeblogService;

#[tonic::async_trait]
impl Weblog for WeblogService {
    async fn unary(&self, request: Request<Value>) -> Result<tonic::Response<Value>, Status> {
        let cx = integration::start_grpc_server_span(request.metadata(), SERVICE_NAME, "Unary");
        let result = handle_unary(request).with_context(cx.clone()).await;
        integration::end_grpc_span(&cx, result.as_ref());
        result.map(tonic::Response::new)
    }

    type ServerStreamStream = BoxStream<Value>;

    async fn server_stream(
        &self,
        _request: Request<Value>,
    ) -> Result<tonic::Response<Self::ServerStreamStream>, Status> {
        Err(Status::unimplemented("ServerStream is not implemented"))
    }

    async fn client_stream(
        &self,
        _request: Request<Streaming<Value>>,
    ) -> Result<tonic::Response<Value>, Status> {
        Err(Status::unimplemented("ClientStream is not implemented"))
    }

    type BidiStream = BoxStream<Value>;

    async fn bidi(
        &self,
        _request: Request<Streaming<Value>>,
    ) -> Result<tonic::Response<Self::BidiStream>, Status> {
        Err(Status::unimplemented("Bidi is not implemented"))
    }
}

async fn handle_unary(request: Request<Value>) -> Result<Value, Status> {
    let raw = match &request.get_ref().kind {
        Some(Kind::StringValue(value)) => value.clone(),
        _ => String::new(),
    };

    let propagation = serde_json::from_str::<PropagationRequest>(&raw)
        .ok()
        .filter(|p| p.action == CONTEXT_PROPAGATION_ACTION);
    let Some(propagation) = propagation else {
        return Ok(string_value(format!("hello {raw}")));
    };

    let mut result = serde_json::json!({ "headers": metadata_to_json(request.metadata()) });
    if let Some(url) = propagation.downstream_url {
        result["downstream_headers"] = downstream_headers(&url).await?;
    }
    Ok(string_value(result.to_string()))
}

async fn downstream_headers(url: &str) -> Result<serde_json::Value, Status> {
    let client = ClientBuilder::new(reqwest::Client::new())
        .with(DatadogClientSpanBackend)
        .build();
    let response = client
        .get(url)
        .timeout(TIMEOUT)
        .send()
        .await
        .map_err(|e| Status::unavailable(format!("downstream call failed: {e}")))?;
    let body = response
        .bytes()
        .await
        .map_err(|e| Status::internal(format!("could not read downstream body: {e}")))?;
    serde_json::from_slice(&body)
        .map_err(|e| Status::internal(format!("downstream returned non-JSON body: {e}")))
}

fn metadata_to_json(metadata: &MetadataMap) -> HashMap<String, Vec<String>> {
    let mut headers: HashMap<String, Vec<String>> = HashMap::new();
    for entry in metadata.iter() {
        if let KeyAndValueRef::Ascii(key, value) = entry {
            if let Ok(value) = value.to_str() {
                headers
                    .entry(key.as_str().to_ascii_lowercase())
                    .or_default()
                    .push(value.to_owned());
            }
        }
    }
    headers
}

fn string_value(value: String) -> Value {
    Value {
        kind: Some(Kind::StringValue(value)),
    }
}
