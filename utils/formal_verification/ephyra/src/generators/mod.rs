//! The properties: one generator per file, registered in PROPERTIES.

use crate::server::Server;

mod baggage;
mod dm;
mod partial_flush;
mod sampling;
mod tid;
mod tracestate;

pub struct Property {
    /// The argument picking the property; its test is tests/parametric/ephyra/test_<name>.py.
    pub name: &'static str,
    /// Runs the property against the server (usually `runner::run` with its generator), returns whether it held.
    pub run: fn(&mut Server) -> bool,
}

pub const PROPERTIES: &[Property] = &[
    Property { name: "dm", run: dm::run },
    Property { name: "tracestate", run: tracestate::run },
    Property { name: "baggage", run: baggage::run },
    Property { name: "tid", run: tid::run },
    Property { name: "sampling", run: sampling::run },
    Property { name: "partial_flush", run: partial_flush::run },
];
