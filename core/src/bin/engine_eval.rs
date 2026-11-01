//! Batch evaluator for the differential tests (tests/oracle).
//!
//! Reads one JSON query per line on stdin, writes one JSON answer per line.
//!   {"op":"now","tz":"Europe/London","ts":1700000000}
//!   {"op":"convert","time":"2026-03-08T02:30:00","from":"America/New_York","to":"UTC","d":"reject"}
//!   {"op":"is_business_day","date":"2026-11-26","cal":"US"}
//!   {"op":"add_business_days","date":"2026-11-20","n":5,"cal":"US"}
//!   {"op":"market_status","ex":"NYSE","ts":1700000000}   (also next_market_open)
//!   {"op":"staleness","timestamp":"2026-10-25T11:00:00Z","max_age":"PT15M"}   (optional "ex": market time, "clock": Unix seconds)
//! `ts` is Unix seconds. Errors come back as {"error":{"code":..,"details":..}}.

use jiff::Timestamp;
use serde_json::{json, Value};
use std::io::{BufRead, BufWriter, Write};
use trm_core::{calendars, convert, markets, now, staleness, Disambiguation};

fn at_string(q: &Value) -> String {
    Timestamp::from_second(q["ts"].as_i64().unwrap()).unwrap().to_string()
}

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
            "is_business_day" => calendars::is_business_day(s("date"), s("cal"), clock),
            "add_business_days" => calendars::add_business_days(s("date"), q["n"].as_i64().unwrap(), s("cal"), clock),
            "market_status" => markets::market_status(s("ex"), Some(&at_string(&q)), clock),
            "next_market_open" => markets::next_market_open(s("ex"), Some(&at_string(&q)), clock),
            "staleness" => {
                // Optional "clock" (Unix seconds) overrides the fixed clock for this query.
                let at = q["clock"].as_i64().map_or(clock, |c| Timestamp::from_second(c).unwrap());
                match q["ex"].as_str() {
                    Some(ex) => staleness::staleness_market(s("timestamp"), s("max_age"), ex, at),
                    None => staleness::staleness(s("timestamp"), s("max_age"), at),
                }
            }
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
