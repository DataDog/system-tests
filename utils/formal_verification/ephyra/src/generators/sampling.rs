//! sampling: `_dd.rule_psr` names the first matching rule (tests/parametric/ephyra/test_sampling.py).

use std::sync::OnceLock;

use ephyra::{Gen, GenExt, gens};
use serde_json::{Value, json};

use crate::server::repo_root;
use crate::strings::chars;

use crate::runner;
use crate::server::Server;

pub fn run(server: &mut Server) -> bool {
    runner::run(server, "sampling", cases(), to_json, 10)
}

/// One rule of tests/parametric/ephyra/sampling_rules.json (the DD_TRACE_SAMPLING_RULES of the library):
/// its field ("service", "name", "resource", "tags" for a single-tag rule, "" for the catch-all), tag key and pattern.
struct Rule {
    field: &'static str,
    key: String,
    pattern: String,
}

/// The rule bank, and how many leading rules probes target: the bank ends with all-`*` rules on tags no probe sets
/// ("absent*", which only an absent tag can fire) and the catch-all.
fn bank() -> &'static (Vec<Rule>, usize) {
    static BANK: OnceLock<(Vec<Rule>, usize)> = OnceLock::new();
    BANK.get_or_init(|| {
        let path = repo_root().join("tests/parametric/ephyra/sampling_rules.json");
        let rules: Value = serde_json::from_str(&std::fs::read_to_string(path).expect("read sampling_rules.json"))
            .expect("parse sampling_rules.json");
        let text = |v: &Value| v.as_str().expect("string pattern").to_string();
        let rules: Vec<Rule> = rules
            .as_array()
            .expect("a list of rules")
            .iter()
            .map(|rule| match rule.get("tags").and_then(Value::as_object) {
                Some(tags) => {
                    let (key, pattern) = tags.iter().next().expect("one tag");
                    Rule { field: "tags", key: key.clone(), pattern: text(pattern) }
                },
                None => match ["service", "name", "resource"].into_iter().find(|f| rule.get(*f).is_some()) {
                    Some(field) => Rule { field, key: String::new(), pattern: text(&rule[field]) },
                    None => Rule { field: "", key: String::new(), pattern: String::new() },
                },
            })
            .collect();
        let targets = rules.iter().position(|r| r.field.is_empty() || r.key.starts_with("absent")).expect("catch-all");
        (rules, targets)
    })
}

/// One root span: rule `rule`'s tag (meta or metric) or field set to a value derived from the rule's pattern
/// (wildcards filled with `fills`, then `edit`), or to `raw`.
#[derive(Clone, Debug)]
#[allow(dead_code)]
struct Probe {
    rule: usize,
    metric: bool,
    fills: Vec<String>,
    edit: (u8, char),
    raw: Option<String>,
    number: f64,
}

type ProbeFields = (usize, bool, Vec<String>, (u8, char), Option<String>, f64);

fn probe_value(p: &Probe) -> String {
    if let Some(raw) = &p.raw {
        return raw.clone();
    }
    let mut out = String::new();
    let mut k = 0;
    for c in bank().0[p.rule].pattern.chars() {
        match c {
            '*' | '?' => {
                let fill = p.fills.get(k).cloned().unwrap_or_default();
                k += 1;
                if c == '*' {
                    out.push_str(&fill);
                } else {
                    out.push(fill.chars().next().unwrap_or('x'));
                }
            },
            _ => out.push(c),
        }
    }
    match p.edit.0 {
        1 => out.push(p.edit.1),
        2 => out.insert(0, p.edit.1),
        3 => {
            out.pop();
        },
        _ => {},
    }
    out
}

fn cases() -> impl Gen<Value = Vec<Probe>> {
    let alphabet = chars("ab-.+xo1/A");
    let fill = gens::string_len(gens::pick_from(alphabet.clone()), 0..=3);
    let edit = (gens::frequency(vec![(3, gens::constant(0u8).boxed()), (2, gens::int(1u8..=3).boxed())]), gens::pick_from(alphabet.clone()));
    let raw = gens::frequency(vec![
        (4, gens::constant(None).boxed()),
        (1, gens::string_len(gens::pick_from(alphabet), 1..=6).map(Some).boxed()),
    ]);
    // integers near the bank's numeric patterns, around i32/u32 limits and 2^53, and a few non-integers
    let interesting = vec![
        0.0, 1.0, 5.0, 7.0, 10.0, 15.0, 19.0, 20.0, 99.0, 100.0, -5.0, -50.0, 1e6, 1e7, 12345678.0, 2147483647.0,
        2147483648.0, 3e9, 4294967296.0, 1e15, 9007199254740992.0, 0.5, 20.1, -0.5, 20.00001, 1000000.5,
    ];
    let number = gens::frequency(vec![
        (3, gens::pick_from(interesting).boxed()),
        (1, gens::int(-20i64..=20_000_000).iso(|i| i as f64, |f: &f64| *f as i64).boxed()),
    ]);
    let probe = (gens::int(0usize..bank().1), gens::bool(), gens::vec(fill).len(0..=3), edit, raw, number)
        .iso(
            |(rule, metric, fills, edit, raw, number): ProbeFields| Probe { rule, metric, fills, edit, raw, number },
            |p: &Probe| (p.rule, p.metric, p.fills.clone(), p.edit, p.raw.clone(), p.number),
        )
        .filter("empty value", |p: &Probe| (p.metric && bank().0[p.rule].field == "tags") || !probe_value(p).is_empty());
    gens::vec(probe).len(1..=16)
}

#[allow(clippy::ptr_arg)] // a fn(&G::Value) for run()
fn to_json(probes: &Vec<Probe>) -> Value {
    let probes: Vec<Value> = probes
        .iter()
        .map(|p| {
            let metric = p.metric && bank().0[p.rule].field == "tags";
            let value = if metric { json!(p.number) } else { json!(probe_value(p)) };
            json!({"rule": p.rule, "metric": metric, "value": value})
        })
        .collect();
    json!({ "probes": probes })
}
