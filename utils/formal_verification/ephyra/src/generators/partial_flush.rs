//! partial_flush: every span reaches the agent once, chunks carry the trace-level tags (tests/parametric/ephyra/test_partial_flush.py).

use ephyra::{Gen, GenExt, classify, gens};
use serde_json::{Value, json};

use crate::runner;
use crate::server::Server;

pub fn run(server: &mut Server) -> bool {
    runner::run(server, "partial_flush", cases(), to_json, 4)
}

/// Raw choices for a span tree of 1-6 spans, normalized by `partial_flush_json`: span i > 0 hangs under span
/// `parents[i-1] % i` (moved up to keep depth <= 3), spans finish sorted by `keys` (stable).
#[derive(Clone, Debug)]
#[allow(dead_code)]
struct PartialFlushCase {
    parents: Vec<u8>,
    keys: Vec<u8>,
    inbound: Option<(Option<i8>, Option<&'static str>)>,
    manual: Option<(bool, u8)>, // (keep, span index % spans)
}

type PfFields = (Vec<u8>, Vec<u8>, Option<(Option<i8>, Option<&'static str>)>, Option<(bool, u8)>);

fn cases() -> impl Gen<Value = PartialFlushCase> {
    let parents = gens::vec(gens::int(0u8..=5)).len(0..=5);
    let keys = gens::vec(gens::int(0u8..=5)).len(6..=6);
    let inbound = gens::option((
        gens::option(gens::pick_from(vec![-1i8, 0, 1, 2])),
        gens::option(gens::pick_from(vec!["synthetics", "rum", "o"])),
    ));
    let manual = gens::option((gens::bool(), gens::int(0u8..=5)));
    (parents, keys, inbound, manual).iso(
        |(parents, keys, inbound, manual): PfFields| PartialFlushCase { parents, keys, inbound, manual },
        |c: &PartialFlushCase| (c.parents.clone(), c.keys.clone(), c.inbound, c.manual),
    )
}

fn to_json(c: &PartialFlushCase) -> Value {
    let mut parents: Vec<usize> = vec![];
    let depth = |parents: &[usize], mut i: usize| {
        let mut d = 0;
        while i > 0 {
            i = parents[i - 1];
            d += 1;
        }
        d
    };
    for (i, raw) in c.parents.iter().enumerate() {
        let mut parent = *raw as usize % (i + 1);
        while depth(&parents, parent) >= 3 {
            parent = parents[parent - 1];
        }
        parents.push(parent);
    }
    let n = parents.len() + 1;
    let mut finish: Vec<usize> = (0..n).collect();
    finish.sort_by_key(|&i| c.keys[i]);
    classify(finish[n - 1] != 0, "root finishes before a descendant");
    classify(c.manual.is_some(), "manual keep/drop");
    classify(c.inbound.is_some_and(|(_, o)| o.is_some()), "inbound origin");
    let inbound = c.inbound.map(|(priority, origin)| json!({"priority": priority, "origin": origin}));
    let manual = c.manual.map(|(keep, i)| json!([if keep { "keep" } else { "drop" }, i as usize % n]));
    json!({"parents": parents, "finish": finish, "inbound": inbound, "manual": manual})
}
