//! Local MCP server over stdio.
//!
//! Same engine, tools and data as the hosted Worker, with no network. Reads one
//! JSON-RPC message per line from stdin and writes one per line to stdout, as the MCP
//! stdio transport specifies. Nothing else is ever written to stdout, and nothing is
//! logged. The clock is this machine's own, reported as `clock_source: "local-host"`.

use jiff::Timestamp;
use serde_json::Value;
use std::io::{self, BufRead, Write};
use trm_core::mcp::{self, Request, MAX_BODY_BYTES};

/// Read one line into `buf`, keeping at most `MAX_BODY_BYTES + 1` bytes. Returns `None`
/// at end of input, otherwise whether the line was longer than the limit (the rest of
/// an over-long line is read and dropped so memory stays bounded).
fn read_line(r: &mut impl BufRead, buf: &mut Vec<u8>) -> io::Result<Option<bool>> {
    buf.clear();
    let mut too_long = false;
    let mut any = false;
    loop {
        let chunk = r.fill_buf()?;
        if chunk.is_empty() {
            return Ok(if any { Some(too_long) } else { None });
        }
        any = true;
        let (take, done) = match chunk.iter().position(|b| *b == b'\n') {
            Some(i) => (i + 1, true),
            None => (chunk.len(), false),
        };
        let room = (MAX_BODY_BYTES + 1).saturating_sub(buf.len());
        if take > room {
            too_long = true;
        }
        buf.extend_from_slice(&chunk[..take.min(room)]);
        r.consume(take);
        if done {
            return Ok(Some(too_long));
        }
    }
}

fn main() {
    if let Some(arg) = std::env::args().nth(1) {
        match arg.as_str() {
            "--version" | "-V" => {
                println!(
                    "time-regulator-mcp {} (tzdata {}, calendars {})",
                    env!("CARGO_PKG_VERSION"),
                    trm_core::tzdata_version(),
                    trm_core::calendars::data_version()
                );
            }
            "--help" | "-h" => {
                println!("time-regulator-mcp: Time Regulator MCP server over stdio (no network, no logging).");
                println!("Run it as an MCP stdio server; it takes no options besides --version.");
            }
            _ => {
                eprintln!("time-regulator-mcp: unknown option. Run it with no arguments as an MCP stdio server.");
                std::process::exit(2);
            }
        }
        return;
    }

    trm_core::set_clock_source("local-host");
    let stdin = io::stdin();
    let mut input = stdin.lock();
    let stdout = io::stdout();
    let mut out = stdout.lock();
    let mut buf = Vec::new();

    loop {
        let too_long = match read_line(&mut input, &mut buf) {
            Ok(Some(t)) => t,
            Ok(None) | Err(_) => return,
        };
        let line: &[u8] = if too_long { &buf } else { buf.trim_ascii() };
        if line.is_empty() {
            continue;
        }

        // Stdio has no HTTP headers. The per-request metadata the modern revision
        // carries in headers is taken from the message itself, so those checks pass
        // and the version and method rules still apply to the body.
        let parsed: Option<Value> = if too_long { None } else { serde_json::from_slice(line).ok() };
        let obj = parsed.as_ref().and_then(Value::as_object);
        // A client's reply to a request we never made: nothing to answer.
        if let Some(o) = obj {
            if !o.contains_key("method") && (o.contains_key("result") || o.contains_key("error")) {
                continue;
            }
        }
        let params = obj.and_then(|o| o.get("params")).and_then(Value::as_object);
        let version = params
            .and_then(|p| p.get("_meta"))
            .and_then(|m| m.get("io.modelcontextprotocol/protocolVersion"))
            .and_then(Value::as_str);
        let method = obj.and_then(|o| o.get("method")).and_then(Value::as_str);
        let name = params.and_then(|p| p.get("name")).and_then(Value::as_str);

        let response = mcp::handle(
            &Request { method: "POST", origin: None, protocol_version: version, mcp_method: method, mcp_name: name, body: line },
            Timestamp::now(),
        );
        if let Some(body) = response.body {
            // serde_json writes compact JSON and escapes newlines, so this is one line.
            if writeln!(out, "{body}").and_then(|_| out.flush()).is_err() {
                return;
            }
        }
    }
}
