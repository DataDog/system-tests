//! Drives the Ephyra properties of tests/parametric/ephyra: the first argument picks the property (see
//! generators::PROPERTIES), i.e. the test file `test_<property>.py`. One `./run.sh PARAMETRIC` run serves every case
//! (see server). Exit codes: 0 property held, 1 property failed (shrunk), 2 infra problem.

mod generators;
mod runner;
mod server;
mod strings;

use std::process::exit;

use generators::PROPERTIES;

fn main() {
    // not an EPHYRA_* variable: Ephyra warns about the ones it doesn't know
    let name = std::env::args().nth(1).unwrap_or_default();
    let Some(property) = PROPERTIES.iter().find(|p| p.name == name) else {
        let names: Vec<&str> = PROPERTIES.iter().map(|p| p.name).collect();
        let what = if name.is_empty() { "missing property".to_string() } else { format!("unknown property {name}") };
        eprintln!("ephyra_parametric: {what} (usage: cargo run -- <{}>)", names.join("|"));
        exit(2);
    };
    let mut server = server::Server::start(&name);
    let passed = (property.run)(&mut server);
    server.finish(passed)
}
