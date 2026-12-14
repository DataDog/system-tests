//! Feature flags endpoints (`/ffe/start`, `/ffe/evaluate`), built when the
//! installed datadog-opentelemetry has the `feature-flags` feature.

use std::sync::Arc;

use axum::{extract::State, http::StatusCode, routing::post, Json, Router};
use datadog_opentelemetry::openfeature::open_feature::{
    Client, EvaluationContext, FlagMetadata, FlagMetadataValue, OpenFeature, StructValue, Value,
};
use datadog_opentelemetry::openfeature::{
    DatadogProvider, DEFAULT_VALUE_ERROR_CODE, FLAG_DISABLED_ERROR_CODE,
};
use serde::Deserialize;
use serde_json::{json, Map, Value as JsonValue};
use tokio::sync::RwLock;

#[derive(Clone, Default)]
pub struct FfeState {
    client: Arc<RwLock<Option<Client>>>,
}

pub fn app() -> Router<FfeState> {
    Router::new()
        .route("/ffe/start", post(start))
        .route("/ffe/evaluate", post(evaluate))
}

/// The flag configuration arrives through Remote Config; the request body is unused.
async fn start(State(state): State<FfeState>) -> Json<JsonValue> {
    let mut api = OpenFeature::singleton_mut().await;
    api.set_provider(DatadogProvider::new()).await;
    *state.client.write().await = Some(api.create_client());
    Json(json!({}))
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct EvaluateRequest {
    flag: String,
    variation_type: String,
    #[serde(default)]
    default_value: JsonValue,
    #[serde(default)]
    targeting_key: Option<String>,
    #[serde(default)]
    attributes: Map<String, JsonValue>,
}

async fn evaluate(
    State(state): State<FfeState>,
    Json(req): Json<EvaluateRequest>,
) -> Result<Json<JsonValue>, StatusCode> {
    let client = state.client.read().await;
    let client = client.as_ref().ok_or(StatusCode::BAD_REQUEST)?;
    let context = context(req.targeting_key.as_deref(), &req.attributes);
    let ctx = Some(&context);
    let flag = req.flag.as_str();
    let default = &req.default_value;
    macro_rules! details {
        ($call:expr, $to_json:expr) => {
            match $call.await {
                Ok(d) => json!({
                    "value": $to_json(d.value),
                    "reason": d.reason.map(|r| r.to_string()),
                    "variant": d.variant,
                    "errorCode": null,
                    "flagMetadata": metadata_to_json(&d.flag_metadata),
                }),
                Err(e) => error_result(default, e.code.to_string(), e.message),
            }
        };
    }
    let result = match req.variation_type.as_str() {
        "BOOLEAN" => details!(client.get_bool_details(flag, ctx, None), |v: bool| json!(v)),
        "STRING" => details!(client.get_string_details(flag, ctx, None), |v: String| json!(v)),
        "INTEGER" => details!(client.get_int_details(flag, ctx, None), |v: i64| json!(v)),
        "NUMERIC" => details!(client.get_float_details(flag, ctx, None), |v: f64| json!(v)),
        _ => details!(
            client.get_struct_details::<StructValue>(flag, ctx, None),
            |v: StructValue| struct_to_json(&v)
        ),
    };
    Ok(Json(result))
}

fn context(targeting_key: Option<&str>, attributes: &Map<String, JsonValue>) -> EvaluationContext {
    let mut context = EvaluationContext::default();
    if let Some(key) = targeting_key {
        context = context.with_targeting_key(key);
    }
    for (name, value) in attributes {
        match value {
            JsonValue::Bool(b) => context.add_custom_field(name.clone(), *b),
            JsonValue::Number(n) => match n.as_i64() {
                Some(i) => context.add_custom_field(name.clone(), i),
                None => context.add_custom_field(name.clone(), n.as_f64().unwrap_or_default()),
            },
            JsonValue::String(s) => context.add_custom_field(name.clone(), s.clone()),
            _ => {}
        }
    }
    context
}

/// OpenFeature for Rust does not pass the caller default to providers, so the
/// provider reports a disabled flag or an allocation without a value as an
/// error code. Those return the caller default without an error.
fn error_result(default: &JsonValue, code: String, message: Option<String>) -> JsonValue {
    let reason = match code.as_str() {
        FLAG_DISABLED_ERROR_CODE => "DISABLED",
        DEFAULT_VALUE_ERROR_CODE => "DEFAULT",
        _ => "ERROR",
    };
    json!({
        "value": default,
        "reason": reason,
        "variant": null,
        "errorCode": (reason == "ERROR").then_some(code),
        "errorMessage": message,
        "flagMetadata": {},
    })
}

fn metadata_to_json(metadata: &FlagMetadata) -> JsonValue {
    JsonValue::Object(
        metadata
            .values
            .iter()
            .map(|(k, v)| {
                let v = match v {
                    FlagMetadataValue::Bool(b) => json!(b),
                    FlagMetadataValue::Int(i) => json!(i),
                    FlagMetadataValue::Float(f) => json!(f),
                    FlagMetadataValue::String(s) => json!(s),
                };
                (k.clone(), v)
            })
            .collect(),
    )
}

fn struct_to_json(value: &StructValue) -> JsonValue {
    JsonValue::Object(value.fields.iter().map(|(k, v)| (k.clone(), value_to_json(v))).collect())
}

fn value_to_json(value: &Value) -> JsonValue {
    match value {
        Value::Bool(b) => json!(b),
        Value::Int(i) => json!(i),
        Value::Float(f) => json!(f),
        Value::String(s) => json!(s),
        Value::Array(items) => JsonValue::Array(items.iter().map(value_to_json).collect()),
        Value::Struct(s) => struct_to_json(s),
    }
}
