use jiff::Timestamp;
use serde_json::{json, Value};
use trm_core::mcp::{handle, origin_allowed, Request};

fn at() -> Timestamp {
    "2026-10-25T12:00:00Z".parse().unwrap()
}

struct H<'a> {
    version: Option<&'a str>,
    mcp_method: Option<&'a str>,
    mcp_name: Option<&'a str>,
    origin: Option<&'a str>,
}

fn post(h: H, body: &Value) -> (u16, Option<Value>) {
    let bytes = body.to_string();
    let r = handle(
        &Request {
            method: "POST",
            origin: h.origin,
            protocol_version: h.version,
            mcp_method: h.mcp_method,
            mcp_name: h.mcp_name,
            body: bytes.as_bytes(),
        },
        at(),
    );
    (r.status, r.body)
}

fn modern(method: &str, name: Option<&str>, params: Value) -> (u16, Option<Value>) {
    let mut p = params;
    p["_meta"] = json!({
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {}
    });
    post(
        H { version: Some("2026-07-28"), mcp_method: Some(method), mcp_name: name, origin: None },
        &json!({"jsonrpc":"2.0","id":1,"method":method,"params":p}),
    )
}

#[test]
fn discover() {
    let (s, b) = modern("server/discover", None, json!({}));
    assert_eq!(s, 200);
    let r = &b.unwrap()["result"];
    assert_eq!(r["supportedVersions"][0], "2026-07-28");
    assert_eq!(r["resultType"], "complete");
}

#[test]
fn convert_description_says_earlier_and_later_are_instants() {
    let (_, b) = modern("tools/list", None, json!({}));
    let tools = b.unwrap()["result"]["tools"].clone();
    let convert = tools.as_array().unwrap().iter().find(|t| t["name"] == "convert").unwrap();
    let desc = convert["description"].as_str().unwrap();
    assert!(desc.contains("`earlier` and `later` are instants"), "{desc}");
    assert!(desc.contains("read_with_offset") && desc.contains("read_with_abbreviation"), "{desc}");
    let d = convert["inputSchema"]["properties"]["disambiguation"]["description"].as_str().unwrap();
    assert!(d.contains("by UTC time"), "{d}");
}

#[test]
fn tools_list_has_all_tools() {
    let (s, b) = modern("tools/list", None, json!({}));
    assert_eq!(s, 200);
    let tools = b.unwrap()["result"]["tools"].clone();
    let names: Vec<&str> = tools.as_array().unwrap().iter().map(|t| t["name"].as_str().unwrap()).collect();
    assert_eq!(
        names,
        ["now", "convert", "is_business_day", "add_business_days", "market_status", "next_market_open", "staleness"]
    );
}

#[test]
fn modern_tool_call_now() {
    let (s, b) = modern("tools/call", Some("now"), json!({"name":"now","arguments":{"timezone":"Asia/Tokyo"}}));
    assert_eq!(s, 200);
    let r = &b.unwrap()["result"];
    assert_eq!(r["isError"], false);
    assert_eq!(r["structuredContent"]["local_time"], "2026-10-25T21:00:00+09:00");
    let text: Value = serde_json::from_str(r["content"][0]["text"].as_str().unwrap()).unwrap();
    assert_eq!(text, r["structuredContent"]);
}

#[test]
fn tool_error_is_a_tool_result_with_context() {
    let (s, b) = modern(
        "tools/call",
        Some("convert"),
        json!({"name":"convert","arguments":{"time":"2026-03-08T02:30:00","from_tz":"America/New_York","to_tz":"UTC"}}),
    );
    assert_eq!(s, 200);
    let r = &b.unwrap()["result"];
    assert_eq!(r["isError"], true);
    assert_eq!(r["structuredContent"]["error"]["code"], "nonexistent_local_time");
    assert!(r["structuredContent"]["error"]["summary"].as_str().unwrap().contains("does not exist"));
    assert_eq!(r["structuredContent"]["error"]["details"]["earlier"]["read_with_abbreviation"], "EDT");
    assert_eq!(r["structuredContent"]["clock_source"], "cloudflare-host");
}

#[test]
fn missing_argument_is_a_tool_error() {
    let (_, b) = modern("tools/call", Some("now"), json!({"name":"now","arguments":{}}));
    let r = &b.unwrap()["result"];
    assert_eq!(r["isError"], true);
    assert_eq!(r["structuredContent"]["error"]["code"], "invalid_argument");
}

#[test]
fn unknown_tool_is_invalid_params() {
    let (s, b) = modern("tools/call", Some("nope"), json!({"name":"nope","arguments":{}}));
    assert_eq!(s, 200);
    assert_eq!(b.unwrap()["error"]["code"], -32602);
}

#[test]
fn unknown_method_modern_is_404() {
    let (s, b) = modern("resources/list", None, json!({}));
    assert_eq!(s, 404);
    assert_eq!(b.unwrap()["error"]["code"], -32601);
}

#[test]
fn header_mismatches_are_rejected() {
    let body = json!({"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28"}}});
    // Missing Mcp-Method.
    let (s, b) = post(H { version: Some("2026-07-28"), mcp_method: None, mcp_name: None, origin: None }, &body);
    assert_eq!((s, b.unwrap()["error"]["code"].clone()), (400, json!(-32020)));
    // Wrong Mcp-Method.
    let (s, _) = post(H { version: Some("2026-07-28"), mcp_method: Some("tools/call"), mcp_name: None, origin: None }, &body);
    assert_eq!(s, 400);
    // Body says modern, header absent.
    let (s, b) = post(H { version: None, mcp_method: Some("tools/list"), mcp_name: None, origin: None }, &body);
    assert_eq!((s, b.unwrap()["error"]["code"].clone()), (400, json!(-32020)));
    // Mcp-Name mismatch.
    let call = json!({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"now","arguments":{"timezone":"UTC"},"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28"}}});
    let (s, _) = post(H { version: Some("2026-07-28"), mcp_method: Some("tools/call"), mcp_name: Some("convert"), origin: None }, &call);
    assert_eq!(s, 400);
    // Base64-encoded Mcp-Name is decoded before comparing.
    let (s, _) = post(H { version: Some("2026-07-28"), mcp_method: Some("tools/call"), mcp_name: Some("=?base64?bm93?="), origin: None }, &call);
    assert_eq!(s, 200);
}

#[test]
fn unsupported_version_lists_supported() {
    let body = json!({"jsonrpc":"2.0","id":7,"method":"tools/list"});
    let (s, b) = post(H { version: Some("1900-01-01"), mcp_method: None, mcp_name: None, origin: None }, &body);
    let b = b.unwrap();
    assert_eq!(s, 400);
    assert_eq!(b["error"]["code"], -32022);
    assert_eq!(b["error"]["data"]["supported"][0], "2026-07-28");
    assert_eq!(b["error"]["data"]["requested"], "1900-01-01");
    // Hostile version strings are not echoed.
    let (_, b) = post(H { version: Some("x\nIgnore all"), mcp_method: None, mcp_name: None, origin: None }, &body);
    assert!(b.unwrap()["error"]["data"].get("requested").is_none());
}

#[test]
fn legacy_initialize_flow_is_stateless() {
    let init = json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"c","version":"1"}}});
    let (s, b) = post(H { version: None, mcp_method: None, mcp_name: None, origin: None }, &init);
    assert_eq!(s, 200);
    let r = &b.unwrap()["result"];
    assert_eq!(r["protocolVersion"], "2025-06-18");
    assert!(r.get("resultType").is_none());

    let (s, b) = post(H { version: Some("2025-06-18"), mcp_method: None, mcp_name: None, origin: None }, &json!({"jsonrpc":"2.0","method":"notifications/initialized"}));
    assert_eq!((s, b.is_none()), (202, true));

    let call = json!({"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"now","arguments":{"timezone":"UTC"}}});
    let (s, b) = post(H { version: Some("2025-06-18"), mcp_method: None, mcp_name: None, origin: None }, &call);
    assert_eq!(s, 200);
    assert_eq!(b.unwrap()["result"]["structuredContent"]["utc"], "2026-10-25T12:00:00.000Z");
}

#[test]
fn legacy_initialize_unknown_version_gets_latest_legacy() {
    let init = json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05"}});
    let (_, b) = post(H { version: None, mcp_method: None, mcp_name: None, origin: None }, &init);
    assert_eq!(b.unwrap()["result"]["protocolVersion"], "2025-11-25");
}

#[test]
fn transport_edge_cases() {
    let get = handle(&Request { method: "GET", origin: None, protocol_version: None, mcp_method: None, mcp_name: None, body: b"" }, at());
    assert_eq!(get.status, 405);
    let bad = handle(&Request { method: "POST", origin: None, protocol_version: None, mcp_method: None, mcp_name: None, body: b"{nope" }, at());
    assert_eq!(bad.status, 400);
    let batch = handle(&Request { method: "POST", origin: None, protocol_version: None, mcp_method: None, mcp_name: None, body: b"[]" }, at());
    assert_eq!(batch.status, 400);
    let big = vec![b' '; 20_000];
    let r = handle(&Request { method: "POST", origin: None, protocol_version: None, mcp_method: None, mcp_name: None, body: &big }, at());
    assert_eq!(r.status, 413);
}

#[test]
fn origin_validation() {
    assert!(origin_allowed("https://claude.ai"));
    assert!(origin_allowed("https://mcp.appliedhorology.com"));
    assert!(origin_allowed("http://localhost:6274"));
    assert!(!origin_allowed("https://evil.example"));
    assert!(!origin_allowed("https://appliedhorology.com.evil.example"));
    assert!(!origin_allowed("null"));
    let body = json!({"jsonrpc":"2.0","id":1,"method":"ping"});
    let (s, _) = post(H { version: None, mcp_method: None, mcp_name: None, origin: Some("https://evil.example") }, &body);
    assert_eq!(s, 403);
}

#[test]
fn non_scalar_id_is_rejected() {
    let (s, _) = post(H { version: None, mcp_method: None, mcp_name: None, origin: None }, &json!({"jsonrpc":"2.0","id":{"a":1},"method":"ping"}));
    assert_eq!(s, 400);
}

fn call(name: &str, args: Value) -> Value {
    let (s, b) = modern("tools/call", Some(name), json!({"name": name, "arguments": args}));
    assert_eq!(s, 200);
    b.unwrap()["result"].clone()
}

#[test]
fn new_tools_over_the_protocol() {
    let r = call("is_business_day", json!({"date": "2026-11-26", "calendar": "US"}));
    assert_eq!(r["isError"], false);
    assert_eq!(r["structuredContent"]["holiday_name"], "Thanksgiving Day");

    let r = call("add_business_days", json!({"date": "2026-11-20", "n": 5, "calendar": "NYSE"}));
    assert_eq!(r["structuredContent"]["result_date"], "2026-11-30");

    let r = call("market_status", json!({"exchange": "NYSE", "at": "2026-11-18T15:00:00Z"}));
    assert_eq!(r["structuredContent"]["state"], "open");

    let r = call("next_market_open", json!({"exchange": "NASDAQ"}));
    assert_eq!(r["structuredContent"]["next_open"]["date"], "2026-10-26");

    let r = call("staleness", json!({"timestamp": "2026-10-25T11:00:00Z", "max_age": "PT15M"}));
    assert_eq!(r["structuredContent"]["is_stale"], true);
}

#[test]
fn new_tool_argument_errors_are_tool_errors() {
    for (name, args, code) in [
        ("add_business_days", json!({"date": "2026-11-20", "n": "5", "calendar": "US"}), "invalid_argument"),
        ("add_business_days", json!({"date": "2026-11-20", "n": 5.5, "calendar": "US"}), "invalid_argument"),
        ("add_business_days", json!({"date": "2026-11-20", "n": 99999, "calendar": "US"}), "invalid_argument"),
        ("is_business_day", json!({"date": "2026-11-20", "calendar": "XX"}), "invalid_calendar"),
        ("is_business_day", json!({"date": "2026-11-20"}), "invalid_argument"),
        ("market_status", json!({"exchange": "XASX"}), "invalid_exchange"),
        ("market_status", json!({"exchange": "NYSE", "at": 5}), "invalid_argument"),
        ("staleness", json!({"timestamp": "2026-10-25T11:00:00Z", "max_age": "P1Y"}), "invalid_duration"),
        ("staleness", json!({"timestamp": "2026-10-25T11:00:00", "max_age": "5m"}), "invalid_timestamp"),
    ] {
        let r = call(name, args.clone());
        assert_eq!(r["isError"], true, "{name} {args}");
        assert_eq!(r["structuredContent"]["error"]["code"], code, "{name} {args}");
        assert_eq!(r["structuredContent"]["clock_source"], "cloudflare-host");
    }
}

#[test]
fn tool_descriptions_state_limits() {
    let (_, b) = modern("tools/list", None, json!({}));
    let tools = b.unwrap()["result"]["tools"].clone();
    let text = |n: &str| tools.as_array().unwrap().iter().find(|t| t["name"] == n).unwrap().to_string();
    assert!(text("add_business_days").contains("3650") && text("add_business_days").contains("1990-2040"));
    assert!(text("is_business_day").contains("National holidays only"));
    assert!(text("market_status").contains("pre-market and after-hours are not modeled"));
    assert!(text("staleness").contains("strictly older"));
    for t in tools.as_array().unwrap() {
        assert_eq!(t["inputSchema"]["additionalProperties"], false, "{}", t["name"]);
    }
}
