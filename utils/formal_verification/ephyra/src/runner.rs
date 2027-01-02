use std::path::Path;

use ephyra::{Config, Gen, check};
use serde_json::Value;

use crate::server::Server;

/// Run the property `name` over cases from `cases`, each sent to the test as `to_json(case)`; shrink up to
/// `failures` failure kinds. Returns whether the property held.
pub fn run<G: Gen>(server: &mut Server, name: &str, cases: G, to_json: fn(&G::Value) -> Value, failures: usize) -> bool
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
