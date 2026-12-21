//! dm: `_dd.p.dm` survives Datadog extract -> inject (tests/parametric/ephyra/test_dm.py).

use ephyra::{Gen, GenExt, classify, gens};
use serde_json::{Value, json};

use crate::runner;
use crate::server::Server;

pub fn run(server: &mut Server) -> bool {
    runner::run(server, "dm", cases(), to_json, 4)
}

/// Inbound Datadog headers. The property applies when `priority` and `dm` are both present.
#[derive(Clone, Debug)]
#[allow(dead_code)] // fields are read through Debug (report) and to_json
struct DmCase {
    trace_id: u64,
    parent_id: u64,
    priority: Option<i8>,
    dm: Option<u8>,
    tags: Vec<(String, String)>,
    origin: Option<String>,
}

type DmFields = (u64, u64, Option<i8>, Option<u8>, Vec<(String, String)>, Option<String>);

fn cases() -> impl Gen<Value = DmCase> {
    let id = || gens::int(1u64..=u64::MAX);
    let priority = gens::option(gens::pick_from(vec![-1i8, 0, 1, 2]));
    // known mechanisms (0..=13 in ddtrace 4.13) half of the time, any u8 otherwise
    let dm = gens::option(gens::one_of(vec![gens::int(0u8..=13).boxed(), gens::int(0u8..=255).boxed()]));
    let key = gens::string_len(gens::pick_from(('a'..='z').collect()), 1..=4)
        .filter("reserved tag", |k: &String| !["dm", "tid", "ts"].contains(&k.as_str()));
    let tags = gens::vec((key, gens::string_len(gens::alphanumeric(), 1..=6))).len(0..=3);
    let origin = gens::option(gens::string_len(gens::alphanumeric(), 1..=8));
    (id(), id(), priority, dm, tags, origin).iso(
        |(trace_id, parent_id, priority, dm, tags, origin): DmFields| DmCase {
            trace_id,
            parent_id,
            priority,
            dm,
            tags,
            origin,
        },
        |c: &DmCase| (c.trace_id, c.parent_id, c.priority, c.dm, c.tags.clone(), c.origin.clone()),
    )
}

fn to_json(c: &DmCase) -> Value {
    classify(c.dm.is_some_and(|dm| dm > 13), "dm outside 0..=13");
    json!({"trace_id": c.trace_id, "parent_id": c.parent_id, "priority": c.priority, "dm": c.dm,
           "tags": c.tags, "origin": c.origin})
}
