//! Batch evaluator for the differential tests (tests/oracle).
//!
//! Reads one JSON query per line on stdin, writes one JSON answer per line.
//!   {"op":"now","tz":"Europe/London","ts":1700000000}
//!   {"op":"convert","time":"2026-03-08T02:30:00","from":"America/New_York","to":"UTC","d":"reject"}
//! `ts` is Unix seconds. Errors come back as {"error":{"code":..,"details":..}}.

use jiff::Timestamp;
use serde_json::{json, Value};
use std::io::{BufRead, BufWriter, Write};
use trm_core::{convert, now, Disambiguation};

fn main() {
    // Fixed clock so `status` is deterministic: 2026-10-25T12:00:00Z.
    let clock = Timestamp::from_second(1_792_929_600).unwrap();
    let stdin = std::io::stdin();
    let mut out = BufWriter::new(std::io::stdout().lock());
    for line in stdin.lock().lines() {
        let q: Value = serde_json::from_str(&line.unwrap()).expect("bad query json");
        let s = |k: &str| q[k].as_str().unwrap_or("");
        let result = match s("op") {
            "now" => now(s("tz"), Timestamp::from_second(q["ts"].as_i64().unwrap()).unwrap()),
            "convert" => convert(
                s("time"), s("from"), s("to"),
                Disambiguation::parse(s("d")).unwrap(), clock,
            ),
            other => panic!("unknown op {other}"),
        };
        let v = match result {
            Ok(v) => v,
            Err(e) => json!({ "error": { "code": e.code, "summary": e.summary, "details": e.details } }),
        };
        writeln!(out, "{v}").unwrap();
        out.flush().unwrap(); // the driver reads line by line
    }
}
