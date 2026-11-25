//! The local stdio binary: one JSON-RPC message per line in, one per line out.

use serde_json::{json, Value};
use std::io::Write;
use std::process::{Command, Stdio};

/// Feed `input` to the binary on stdin, return (stdout lines parsed, raw stderr, exit ok).
fn run(input: &[u8]) -> (Vec<Value>, String, bool) {
    let mut child = Command::new(env!("CARGO_BIN_EXE_time-regulator-mcp"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(input).unwrap();
    let out = child.wait_with_output().unwrap();
    let lines = String::from_utf8(out.stdout)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).expect("every stdout line is one JSON message"))
        .collect();
    (lines, String::from_utf8_lossy(&out.stderr).into_owned(), out.status.success())
}

fn msgs(items: &[Value]) -> Vec<u8> {
    items.iter().flat_map(|v| format!("{v}\n").into_bytes()).collect()
}

#[test]
fn legacy_session_initialize_list_and_call() {
    let (out, err, ok) = run(&msgs(&[
        json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}),
        json!({"jsonrpc":"2.0","method":"notifications/initialized"}),
        json!({"jsonrpc":"2.0","id":2,"method":"tools/list"}),
        json!({"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"now","arguments":{"timezone":"Asia/Tokyo"}}}),
    ]));
    assert!(ok && err.is_empty(), "clean exit and nothing on stderr: {err:?}");
    // The notification gets no reply, so three answers for four messages.
    assert_eq!(out.len(), 3);
    assert_eq!(out[0]["id"], 1);
    assert_eq!(out[0]["result"]["serverInfo"]["name"], "time-regulator-mcp");
    assert_eq!(out[1]["result"]["tools"].as_array().unwrap().len(), 7);
    let r = &out[2]["result"];
    assert_eq!(r["isError"], false);
    assert_eq!(r["structuredContent"]["timezone"], "Asia/Tokyo");
    // This machine's clock, not the Cloudflare host's.
    assert_eq!(r["structuredContent"]["clock_source"], "local-host");
    assert!(r["structuredContent"]["retrieved_at"].is_string());
}

#[test]
fn modern_revision_works_without_http_headers() {
    let meta = json!({"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"t","version":"1"},"io.modelcontextprotocol/clientCapabilities":{}});
    let (out, _, ok) = run(&msgs(&[
        json!({"jsonrpc":"2.0","id":1,"method":"server/discover","params":{"_meta":meta}}),
        json!({"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"is_business_day","arguments":{"date":"2026-12-25","calendar":"US"},"_meta":meta}}),
    ]));
    assert!(ok);
    assert_eq!(out[0]["result"]["supportedVersions"][0], "2026-07-28");
    assert_eq!(out[1]["result"]["structuredContent"]["is_business_day"], false);
    assert_eq!(out[1]["result"]["resultType"], "complete");
}

#[test]
fn errors_stay_json_rpc_and_the_loop_keeps_going() {
    let mut input = b"not json at all\n\n   \r\n".to_vec();
    input.extend(msgs(&[
        json!([{"jsonrpc":"2.0","id":1,"method":"ping"}]),
        json!({"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"now","arguments":{"timezone":"Asia/Tokyo","bogus":"x"}}}),
        // A reply to a request this server never made: ignored, no output.
        json!({"jsonrpc":"2.0","id":99,"result":{}}),
        json!({"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"now","arguments":{"timezone":"UTC"}}}),
    ]));
    let (out, _, ok) = run(&input);
    assert!(ok);
    assert_eq!(out.len(), 4);
    assert_eq!(out[0]["error"]["code"], -32700);
    assert_eq!(out[1]["error"]["code"], -32600);
    assert_eq!(out[2]["result"]["isError"], true);
    assert_eq!(out[2]["result"]["structuredContent"]["error"]["code"], "invalid_argument");
    assert_eq!(out[3]["result"]["isError"], false);
}

#[test]
fn oversized_line_is_refused_and_the_next_line_still_works() {
    let mut input = vec![b'a'; 3 * 1024 * 1024];
    input.push(b'\n');
    input.extend(msgs(&[json!({"jsonrpc":"2.0","id":7,"method":"ping"})]));
    let (out, _, ok) = run(&input);
    assert!(ok);
    assert_eq!(out.len(), 2);
    assert_eq!(out[0]["error"]["message"], "Request body too large");
    assert_eq!(out[1]["id"], 7);
}

#[test]
fn last_message_without_a_trailing_newline_is_answered() {
    let (out, _, ok) = run(br#"{"jsonrpc":"2.0","id":5,"method":"ping"}"#);
    assert!(ok);
    assert_eq!(out.len(), 1);
    assert_eq!(out[0]["id"], 5);
}

#[test]
fn version_flag_prints_data_versions_and_unknown_flag_fails() {
    let o = Command::new(env!("CARGO_BIN_EXE_time-regulator-mcp")).arg("--version").output().unwrap();
    let s = String::from_utf8(o.stdout).unwrap();
    assert!(o.status.success() && s.starts_with("time-regulator-mcp ") && s.contains("tzdata") && s.contains("calendars"), "{s}");
    let o = Command::new(env!("CARGO_BIN_EXE_time-regulator-mcp")).arg("--bogus").output().unwrap();
    assert_eq!(o.status.code(), Some(2));
    assert!(o.stdout.is_empty());
}
