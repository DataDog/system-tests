//! Feature flags endpoints (`POST /ffe`), built when the installed
//! datadog-opentelemetry has the `feature-flags` feature.

use std::sync::{Arc, OnceLock};

use axum::{http::StatusCode, routing::post, Json, Router};
use datadog_opentelemetry::openfeature::open_feature::{
    Client, EvaluationContext, OpenFeature, StructValue, Value,
};
use datadog_opentelemetry::openfeature::DatadogProvider;
use opentelemetry_sdk::metrics::SdkMeterProvider;
use serde::Deserialize;
use serde_json::{json, Map, Value as JsonValue};

static CLIENT: OnceLock<Arc<Client>> = OnceLock::new();
static METER_PROVIDER: OnceLock<SdkMeterProvider> = OnceLock::new();

/// Starts metrics and registers the provider at startup, so Remote Config
/// subscribes before the first request.
pub async fn init() {
    let _ = METER_PROVIDER.set(datadog_opentelemetry::metrics().init());
    let mut api = OpenFeature::singleton_mut().await;
    api.set_provider(DatadogProvider::new()).await;
    let _ = CLIENT.set(Arc::new(api.create_client()));
}

/// Sends buffered exposures and evaluation metrics.
pub fn flush() {
    datadog_opentelemetry::openfeature::flush();
    if let Some(meter_provider) = METER_PROVIDER.get() {
        let _ = meter_provider.force_flush();
    }
}

pub fn routes<S: Clone + Send + Sync + 'static>() -> Router<S> {
    Router::new().route("/ffe", post(evaluate))
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct FfeRequest {
    flag: String,
    variation_type: String,
    #[serde(default)]
    default_value: JsonValue,
    #[serde(default)]
    targeting_key: Option<String>,
    #[serde(default)]
    targeting_keys: Vec<String>,
    #[serde(default)]
    attributes: Map<String, JsonValue>,
}

async fn evaluate(Json(req): Json<FfeRequest>) -> Result<Json<JsonValue>, StatusCode> {
    let client = CLIENT.get().ok_or(StatusCode::SERVICE_UNAVAILABLE)?;
    let targeting_keys = if req.targeting_keys.is_empty() {
        vec![req.targeting_key.clone()]
    } else {
        req.targeting_keys.iter().cloned().map(Some).collect()
    };
    let mut result = json!({});
    for targeting_key in &targeting_keys {
        let context = context(targeting_key.as_deref(), &req.attributes);
        result = evaluate_one(client, &req.flag, &req.variation_type, &req.default_value, &context).await;
    }
    result["count"] = json!(targeting_keys.len());
    Ok(Json(result))
}

pub(crate) fn context(targeting_key: Option<&str>, attributes: &Map<String, JsonValue>) -> EvaluationContext {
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

/// Evaluates one flag and returns `{value, reason, errorCode, errorMessage, variant}`.
pub(crate) async fn evaluate_one(
    client: &Client,
    flag: &str,
    variation_type: &str,
    default: &JsonValue,
    context: &EvaluationContext,
) -> JsonValue {
    let ctx = Some(context);
    macro_rules! details {
        ($call:expr, $to_json:expr) => {
            match $call.await {
                Ok(d) => json!({
                    "value": $to_json(d.value),
                    "reason": d.reason.map(|r| r.to_string()),
                    "variant": d.variant,
                    "errorCode": null,
                }),
                Err(e) => error_result(default, e.code.to_string(), e.message),
            }
        };
    }
    match variation_type {
        "BOOLEAN" => details!(client.get_bool_details(flag, ctx, None), |v: bool| json!(v)),
        "STRING" => details!(client.get_string_details(flag, ctx, None), |v: String| json!(v)),
        "INTEGER" => details!(client.get_int_details(flag, ctx, None), |v: i64| json!(v)),
        "NUMERIC" => details!(client.get_float_details(flag, ctx, None), |v: f64| json!(v)),
        _ => details!(
            client.get_struct_details::<StructValue>(flag, ctx, None),
            |v: StructValue| struct_to_json(&v)
        ),
    }
}

/// OpenFeature for Rust does not pass the caller default to providers, so the
/// provider reports a disabled flag or an allocation without a value as an
/// error code. Those return the caller default without an error.
fn error_result(default: &JsonValue, code: String, message: Option<String>) -> JsonValue {
    let reason = match code.as_str() {
        datadog_opentelemetry::openfeature::FLAG_DISABLED_ERROR_CODE => "DISABLED",
        datadog_opentelemetry::openfeature::DEFAULT_VALUE_ERROR_CODE => "DEFAULT",
        _ => "ERROR",
    };
    let error = (reason == "ERROR").then_some(code);
    json!({
        "value": default,
        "reason": reason,
        "variant": null,
        "errorCode": error,
        "errorMessage": message,
    })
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
