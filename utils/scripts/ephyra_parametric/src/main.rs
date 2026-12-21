//! Drives tests/parametric/test_ephyra.py with Ephyra; the first argument (dm, tracestate, baggage, tid, sampling,
//! partial_flush) picks the property, i.e. the test `Test_Ephyra::test_<property>`. One `./run.sh PARAMETRIC` run (one
//! library container) serves every case through two FIFOs: the property closure writes a JSON case to `cases` and
//! reads the JSON verdict from `verdicts`. Exit codes: 0 property held, 1 property failed (shrunk), 2 infra problem.

use std::fs::{File, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, exit};
use std::sync::{OnceLock, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use ephyra::{BoxGen, Config, Gen, GenExt, TestResult, check, classify, gens};
use serde_json::{Value, json};

const PROPERTIES: [&str; 6] = ["dm", "tracestate", "baggage", "tid", "sampling", "partial_flush"];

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

fn dm_cases() -> impl Gen<Value = DmCase> {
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

fn dm_json(c: &DmCase) -> Value {
    classify(c.dm.is_some_and(|dm| dm > 13), "dm outside 0..=13");
    json!({"trace_id": c.trace_id, "parent_id": c.parent_id, "priority": c.priority, "dm": c.dm,
           "tags": c.tags, "origin": c.origin})
}

fn chars(s: &str) -> Vec<char> {
    s.chars().collect()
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

/// Strings of `short` length most of the time, long ones (to reach the 256-char dd value limit) otherwise.
fn short_or_long(alphabet: &str, short: std::ops::RangeInclusive<usize>) -> BoxGen<String> {
    gens::frequency(vec![
        (4, gens::string_len(gens::pick_from(chars(alphabet)), short).boxed()),
        // one repeated char: shrinks to the shortest failing length without touching every char
        (
            1,
            (gens::pick_from(chars(alphabet)), gens::int(150usize..=240))
                .iso(
                    |(c, n): (char, usize)| c.to_string().repeat(n),
                    |s: &String| (s.chars().next().unwrap_or('a'), s.len()),
                )
                .boxed(),
        ),
    ])
    .boxed()
}

fn tracestate_cases() -> impl Gen<Value = TracestateCase> {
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

fn tracestate_json(c: &TracestateCase) -> Value {
    classify(c.members.iter().any(|(k, _)| k.ends_with("dd")), "a foreign key ends in dd");
    classify(c.dd.is_some(), "has a dd member");
    let dd = c.dd.as_ref().map(|d| json!({"s": d.s, "o": d.o, "tags": d.tags}));
    json!({"trace_id": c.trace_id, "parent_id": c.parent_id, "sampled": c.sampled, "members": c.members,
           "dd": dd, "dd_pos": c.dd_pos})
}

/// Inbound Datadog ids + baggage items (raw, the test percent-encodes them).
#[derive(Clone, Debug)]
#[allow(dead_code)]
struct BaggageCase {
    trace_id: u64,
    parent_id: u64,
    items: Vec<(String, String)>,
}

fn baggage_cases() -> impl Gen<Value = BaggageCase> {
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

fn baggage_json(c: &BaggageCase) -> Value {
    classify(c.items.iter().any(|(_, v)| v.contains('%')), "a value contains %");
    json!({"trace_id": c.trace_id, "parent_id": c.parent_id, "items": c.items})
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

fn tid_cases() -> impl Gen<Value = TidCase> {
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

fn tid_json(c: &TidCase) -> Value {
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

/// One rule of "sampling_rules" in tests/parametric/ephyra_cases.json (the DD_TRACE_SAMPLING_RULES of the library):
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
        let path = repo_root().join("tests/parametric/ephyra_cases.json");
        let cases: Value = serde_json::from_str(&std::fs::read_to_string(path).expect("read ephyra_cases.json"))
            .expect("parse ephyra_cases.json");
        let text = |v: &Value| v.as_str().expect("string pattern").to_string();
        let rules: Vec<Rule> = cases["sampling_rules"]
            .as_array()
            .expect("sampling_rules")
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

fn sampling_cases() -> impl Gen<Value = Vec<Probe>> {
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
fn sampling_json(probes: &Vec<Probe>) -> Value {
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

fn partial_flush_cases() -> impl Gen<Value = PartialFlushCase> {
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

fn partial_flush_json(c: &PartialFlushCase) -> Value {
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

fn repo_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().expect("repo root")
}

fn infra_problem(child: &mut Child, log: &Path, what: &str) -> ! {
    let _ = child.kill();
    let text = std::fs::read_to_string(log).unwrap_or_default();
    let tail: Vec<&str> = text.lines().rev().take(40).collect();
    eprintln!("{}", tail.into_iter().rev().collect::<Vec<_>>().join("\n"));
    eprintln!("ephyra_parametric: infra problem: {what} (pytest log: {}), stopping", log.display());
    exit(2);
}

/// Open `path` on a thread (opening a FIFO blocks until the other side opens it) while watching pytest.
fn open_fifo(child: &mut Child, log: &Path, path: PathBuf, write: bool) -> File {
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || tx.send(OpenOptions::new().read(!write).write(write).open(path)));
    loop {
        match rx.recv_timeout(Duration::from_millis(200)) {
            Ok(file) => return file.expect("open fifo"),
            Err(mpsc::RecvTimeoutError::Timeout) => {
                if let Ok(Some(status)) = child.try_wait() {
                    infra_problem(child, log, &format!("pytest exited ({status}) before serving cases"));
                }
            },
            Err(e) => panic!("fifo opener: {e}"),
        }
    }
}

/// The running pytest process and its two FIFOs.
struct Server {
    child: Child,
    log: PathBuf,
    cases: File,
    verdicts: BufReader<File>,
    evaluated: u32,
    evaluating: Duration,
}

impl Server {
    /// Send one case and turn the verdict into a TestResult. I/O and protocol errors stop the run (exit 2): Ephyra
    /// would take a panic for a property failure and shrink it.
    fn evaluate(&mut self, case: Value) -> TestResult {
        let t = Instant::now();
        let line = case.to_string();
        if let Err(e) = writeln!(self.cases, "{line}").and_then(|()| self.cases.flush()) {
            infra_problem(&mut self.child, &self.log, &format!("writing case {line}: {e}"));
        }
        let mut verdict = String::new();
        match self.verdicts.read_line(&mut verdict) {
            Ok(0) => infra_problem(&mut self.child, &self.log, "pytest closed the verdicts pipe"),
            Ok(_) => {},
            Err(e) => infra_problem(&mut self.child, &self.log, &format!("reading verdict: {e}")),
        }
        self.evaluated += 1;
        self.evaluating += t.elapsed();
        let verdict: Value = serde_json::from_str(&verdict)
            .unwrap_or_else(|e| infra_problem(&mut self.child, &self.log, &format!("bad verdict {verdict:?}: {e}")));
        if let Some(reason) = verdict.get("discard").and_then(Value::as_str) {
            return TestResult::discard(reason);
        }
        match verdict.get("ok").and_then(Value::as_bool) {
            Some(true) => TestResult::Pass,
            Some(false) => {
                eprintln!("ephyra_parametric: {line} FAILED: {}", verdict["message"].as_str().unwrap_or(""));
                // the constant kind is the message: failures of one kind share one shrink signature
                TestResult::fail(verdict["kind"].as_str().unwrap_or("property failed"))
            },
            None => infra_problem(&mut self.child, &self.log, &format!("case {line} raised {}", verdict["error"])),
        }
    }
}

/// Run the property `name` over cases from `cases`, each sent to the test as `to_json(case)`.
fn run<G: Gen>(server: &mut Server, name: &str, cases: G, to_json: fn(&G::Value) -> Value, failures: usize) -> bool
where
    G::Value: Clone + std::fmt::Debug,
{
    let mut config = Config::default()
        .name(format!("ephyra_parametric_{name}"))
        .tests(200)
        .failures(failures)
        .regressions_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join(".ephyra/regressions"));
    config.target.tests = 0; // no target() scores: skip the targeted phase
    let report = check(&config, cases, |case: G::Value| server.evaluate(to_json(&case)));
    println!("{report}");
    report.passed()
}

fn main() {
    // not an EPHYRA_* variable: Ephyra warns about the ones it doesn't know
    let property = std::env::args().nth(1).unwrap_or_else(|| "dm".to_string());
    if !PROPERTIES.contains(&property.as_str()) {
        eprintln!("ephyra_parametric: unknown property {property} (usage: cargo run -- [{}])", PROPERTIES.join("|"));
        exit(2);
    }
    let test = format!("tests/parametric/test_ephyra.py::Test_Ephyra::test_{property}");
    let root = repo_root();
    let dir = std::env::temp_dir().join(format!("ephyra_parametric.{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("temp dir");
    for name in ["cases", "verdicts"] {
        let status = Command::new("mkfifo").arg(dir.join(name)).status().expect("mkfifo");
        assert!(status.success(), "mkfifo failed");
    }
    let log = dir.join("pytest.log");

    let started = Instant::now();
    let mut skip_build = vec![];
    if std::env::var_os("SKIP_PARAMETRIC_BUILD").is_some() {
        skip_build.push("--skip-parametric-build");
    }
    let library = std::env::var("TEST_LIBRARY").unwrap_or_else(|_| "python".to_string());
    let mut child = Command::new("./run.sh")
        .arg("PARAMETRIC")
        .args(&skip_build)
        .args([test.as_str(), "-n0", "--color=no"])
        .env("TEST_LIBRARY", &library)
        .env("EPHYRA_PARAMETRIC_LIBRARY_ENV", std::env::var("LIBRARY_ENV").unwrap_or_else(|_| "{}".into()))
        .env("EPHYRA_PARAMETRIC_PIPE", &dir)
        .stdout(File::create(&log).expect("log"))
        .stderr(File::create(dir.join("pytest.stderr.log")).expect("log"))
        .current_dir(&root)
        .spawn()
        .expect("spawn ./run.sh");
    let cases = open_fifo(&mut child, &log, dir.join("cases"), true);
    let verdicts = BufReader::new(open_fifo(&mut child, &log, dir.join("verdicts"), false));
    let startup = started.elapsed();
    eprintln!("ephyra_parametric: {library} library ready after {startup:.1?}, property {property}");

    let mut server = Server { child, log, cases, verdicts, evaluated: 0, evaluating: Duration::ZERO };
    let passed = match property.as_str() {
        "dm" => run(&mut server, "dm", dm_cases(), dm_json, 4),
        "tracestate" => run(&mut server, "tracestate", tracestate_cases(), tracestate_json, 4),
        "baggage" => run(&mut server, "baggage", baggage_cases(), baggage_json, 4),
        "tid" => run(&mut server, "tid", tid_cases(), tid_json, 4),
        // one failure kind per probe kind and direction
        "sampling" => run(&mut server, "sampling", sampling_cases(), sampling_json, 10),
        _ => run(&mut server, "partial_flush", partial_flush_cases(), partial_flush_json, 4),
    };

    let Server { mut child, log, cases, evaluated, evaluating, .. } = server;
    drop(cases); // EOF: the test returns and pytest exits
    let status = child.wait().expect("wait pytest");
    println!(
        "timings: startup {startup:.1?}, {evaluated} cases in {evaluating:.1?} ({:.1?} per case), total {:.1?}",
        evaluating / evaluated.max(1),
        started.elapsed()
    );
    if !status.success() {
        eprintln!("ephyra_parametric: pytest exited with {status} (log: {})", log.display());
        exit(2);
    }
    let _ = std::fs::remove_dir_all(&dir);
    exit(if passed { 0 } else { 1 });
}
