//! baggage: inbound baggage round-trips (tests/parametric/ephyra/test_baggage.py).

use ephyra::{Gen, GenExt, classify, gens};
use serde_json::{Value, json};

use crate::strings::chars;

use crate::runner;
use crate::server::Server;

pub fn run(server: &mut Server) -> bool {
    runner::run(server, "baggage", cases(), to_json, 4)
}

/// Inbound Datadog ids + baggage items (raw, the test percent-encodes them).
#[derive(Clone, Debug)]
#[allow(dead_code)]
struct BaggageCase {
    trace_id: u64,
    parent_id: u64,
    items: Vec<(String, String)>,
}

fn cases() -> impl Gen<Value = BaggageCase> {
    let id = || gens::int(1u64..=u64::MAX);
    let key = gens::string_len(gens::pick_from(chars("abkxyz019-_.")), 1..=6);
    // biased toward "%" + hex digits (pre-encoded-looking text), separators, URL chars and non-ASCII
    let value = gens::string_len(gens::pick_from(chars("%%%442AaFf =,;/:?&\"'é€😀+")), 1..=12)
        .filter("ows", |v: &String| v.trim() == v);
    let items = gens::vec((key, value)).len(1..=5);
    (id(), id(), items).iso(
        |(trace_id, parent_id, items)| BaggageCase { trace_id, parent_id, items },
        |c: &BaggageCase| (c.trace_id, c.parent_id, c.items.clone()),
    )
}

fn to_json(c: &BaggageCase) -> Value {
    classify(c.items.iter().any(|(_, v)| v.contains('%')), "a value contains %");
    json!({"trace_id": c.trace_id, "parent_id": c.parent_id, "items": c.items})
}
