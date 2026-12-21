//! tracestate: foreign members pass through after one leading dd member (tests/parametric/ephyra/test_tracestate.py).

use ephyra::{Gen, GenExt, classify, gens};
use serde_json::{Value, json};

use crate::strings::{chars, short_or_long};

use crate::runner;
use crate::server::Server;

pub fn run(server: &mut Server) -> bool {
    runner::run(server, "tracestate", cases(), to_json, 4)
}

/// Inbound traceparent + tracestate: foreign members, and an optional dd member inserted at `dd_pos`.
#[derive(Clone, Debug)]
#[allow(dead_code)]
struct TracestateCase {
    trace_id: u64,
    parent_id: u64,
    sampled: bool,
    members: Vec<(String, String)>,
    dd: Option<DdMember>,
    dd_pos: u8,
}

#[derive(Clone, Debug)]
#[allow(dead_code)]
struct DdMember {
    s: Option<i8>,
    o: Option<String>,
    tags: Vec<(String, String)>,
}

type TsFields = (u64, u64, bool, Vec<(String, String)>, Option<DdMember>, u8);


fn cases() -> impl Gen<Value = TracestateCase> {
    let id = || gens::int(1u64..=u64::MAX);
    // keys ending in "dd" are what an unanchored "dd=" lookup confuses with the dd member
    const BASES: [&str; 7] = ["o", "a", "x", "t", "foo", "rojo", "vendor"]; // distinct first letters, see `back`
    let base = gens::pick_from(BASES.to_vec());
    let suffix = gens::frequency(vec![
        (2, gens::pick_from(vec!["", "1", "-x"]).boxed()),
        (3, gens::pick_from(vec!["d", "dd", "_dd", "-dd", "/dd", "*dd"]).boxed()),
    ]);
    let tenant = gens::option(gens::pick_from(vec!["dd", "d", "sys", "xdd"]));
    // leak: the shrinker needs the parts back as the &'static str the pick_from gens hold
    let part = |s: &str| -> &'static str { Box::leak(s.to_string().into_boxed_str()) };
    let key = (base, suffix, tenant).iso(
        |(b, s, t): (&str, &str, Option<&str>)| match t {
            Some(t) => format!("{b}{s}@{t}"),
            None => format!("{b}{s}"),
        },
        move |k: &String| {
            let (simple, tenant) = match k.split_once('@') {
                Some((s, t)) => (s, Some(part(t))),
                None => (k.as_str(), None),
            };
            let base = BASES.iter().find(|b| simple.starts_with(b.chars().next().unwrap())).copied().unwrap_or("o");
            (base, part(&simple[base.len().min(simple.len())..]), tenant)
        },
    );
    // chr = %x20 / nblk-chr, without "," and "="; no leading/trailing space (OWS is a known gap)
    let value = gens::string_len(gens::pick_from(chars("abz019:;~-_./ ")), 1..=10)
        .filter("ows", |v: &String| !v.starts_with(' ') && !v.ends_with(' '));
    let members = gens::vec((key, value)).len(1..=8);
    // dd value: printable without , ; = : (":" separates fields), "~" encodes "="
    let dd_chars = "abcxyz0189_-./~";
    let tag_key = gens::frequency(vec![
        (1, gens::constant("usr.id".to_string()).boxed()),
        (2, gens::string_len(gens::pick_from(chars("abcxyz.-_")), 1..=5).boxed()),
    ])
    .filter("reserved tag", |k: &String| !["dm", "tid", "ts", "p"].contains(&k.as_str()));
    let tags = gens::vec((tag_key, short_or_long(dd_chars, 1..=8))).len(0..=3);
    let dd = gens::option(
        (gens::option(gens::pick_from(vec![-1i8, 0, 1, 2])), gens::option(short_or_long(dd_chars, 1..=8)), tags)
            .iso(|(s, o, tags)| DdMember { s, o, tags }, |d: &DdMember| (d.s, d.o.clone(), d.tags.clone())),
    );
    (id(), id(), gens::bool(), members, dd, gens::int(0u8..=8)).iso(
        |(trace_id, parent_id, sampled, members, dd, dd_pos): TsFields| TracestateCase {
            trace_id,
            parent_id,
            sampled,
            members,
            dd,
            dd_pos,
        },
        |c: &TracestateCase| (c.trace_id, c.parent_id, c.sampled, c.members.clone(), c.dd.clone(), c.dd_pos),
    )
}

fn to_json(c: &TracestateCase) -> Value {
    classify(c.members.iter().any(|(k, _)| k.ends_with("dd")), "a foreign key ends in dd");
    classify(c.dd.is_some(), "has a dd member");
    let dd = c.dd.as_ref().map(|d| json!({"s": d.s, "o": d.o, "tags": d.tags}));
    json!({"trace_id": c.trace_id, "parent_id": c.parent_id, "sampled": c.sampled, "members": c.members,
           "dd": dd, "dd_pos": c.dd_pos})
}
