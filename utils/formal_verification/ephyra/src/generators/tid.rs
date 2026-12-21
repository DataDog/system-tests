//! tid: every outbound encoding of the trace id names one 128-bit trace (tests/parametric/ephyra/test_tid.py).

use ephyra::{Gen, GenExt, classify, gens};
use serde_json::{Value, json};

use crate::strings::chars;

use crate::runner;
use crate::server::Server;

pub fn run(server: &mut Server) -> bool {
    runner::run(server, "tid", cases(), to_json, 4)
}

/// Inbound ids in tracecontext and/or Datadog headers, with a tid (tracestate t.tid / _dd.p.tid) that agrees with
/// the traceparent upper bits or not, and optionally uppercase hex.
#[derive(Clone, Debug)]
#[allow(dead_code)]
struct TidCase {
    mode: &'static str,
    low: u64,
    upper: u64,
    parent_id: u64,
    sampled: bool,
    tid: Option<(u8, u64, String)>, // kind (same as upper, other, zero, short, garbage), other value, short/garbage text
    upcase_tid: bool,
    upcase_ids: bool,
}

type TidFields = (&'static str, u64, u64, u64, bool, Option<(u8, u64, String)>, (bool, bool));

fn cases() -> impl Gen<Value = TidCase> {
    let id = || gens::int(1u64..=u64::MAX);
    let upper = gens::frequency(vec![(2, gens::constant(0u64).boxed()), (1, id().boxed())]);
    let text = gens::string_len(gens::pick_from(chars("0123456789abcdefABCDEFxz-_")), 1..=20);
    let tid = gens::option((gens::int(0u8..=4), id(), text));
    (gens::pick_from(vec!["w3c", "dd", "both"]), id(), upper, id(), gens::bool(), tid, (gens::bool(), gens::bool())).iso(
        |(mode, low, upper, parent_id, sampled, tid, (upcase_tid, upcase_ids)): TidFields| TidCase {
            mode,
            low,
            upper,
            parent_id,
            sampled,
            tid,
            upcase_tid,
            upcase_ids,
        },
        |c: &TidCase| {
            (c.mode, c.low, c.upper, c.parent_id, c.sampled, c.tid.clone(), (c.upcase_tid, c.upcase_ids))
        },
    )
}

fn to_json(c: &TidCase) -> Value {
    let tid = c.tid.as_ref().map(|(kind, other, text)| {
        let tid = match kind {
            0 => format!("{:016x}", c.upper),
            1 => format!("{other:016x}"),
            2 => "0".repeat(16),
            3 => text.chars().filter(char::is_ascii_hexdigit).take(15).collect::<String>(),
            _ => text.clone(),
        };
        if c.upcase_tid { tid.to_uppercase() } else { tid }
    });
    classify(c.upper == 0, "upper 64 bits zero");
    classify(c.upcase_tid || c.upcase_ids, "uppercase hex");
    json!({"mode": c.mode, "low": c.low, "upper": c.upper, "parent_id": c.parent_id, "sampled": c.sampled,
           "tid": tid.filter(|t| !t.is_empty()), "upcase_ids": c.upcase_ids})
}
