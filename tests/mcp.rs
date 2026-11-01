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

// ---- rate limiting and logging ----

use trm_core::mcp::{rate_limited, LogEntry, Response};

fn modern_response(name: &str, args: Value) -> Response {
    let body = json!({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {
            "name": name, "arguments": args,
            "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
        }
    })
    .to_string();
    handle(
        &Request {
            method: "POST",
            origin: None,
            protocol_version: Some("2026-07-28"),
            mcp_method: Some("tools/call"),
            mcp_name: Some(name),
            body: body.as_bytes(),
        },
        at(),
    )
}

#[test]
fn rate_limited_is_429_with_retry_after() {
    let r = rate_limited();
    assert_eq!(r.status, 429);
    assert_eq!(r.retry_after, Some(60));
    let b = r.body.unwrap();
    assert_eq!(b["error"]["code"], -32029);
    assert_eq!(b["error"]["data"]["retry_after_seconds"], 60);
    assert!(b["error"]["message"].as_str().unwrap().contains("Too many requests"));
    // Logged as a refusal, with no tool and no target.
    assert_eq!(r.log, Some(LogEntry::rejected()));
    // Ordinary answers never carry Retry-After.
    assert_eq!(modern_response("now", json!({"timezone": "UTC"})).retry_after, None);
}

#[test]
fn log_has_tool_target_and_outcome_only() {
    let ok = modern_response("market_status", json!({"exchange": "nyse"}));
    let log = ok.log.unwrap();
    assert_eq!(log.tool, Some("market_status"));
    assert_eq!(log.target.as_deref(), Some("XNYS"));
    assert_eq!(log.outcome, "ok");
    let v: Value = serde_json::from_str(&log.to_json()).unwrap();
    let keys: Vec<&str> = v.as_object().unwrap().keys().map(String::as_str).collect();
    assert_eq!(keys, ["outcome", "target", "tool"]);

    let ok = modern_response("add_business_days", json!({"date": "2026-11-20", "n": 3, "calendar": "de"}));
    assert_eq!(ok.log.unwrap().target.as_deref(), Some("DE"));

    // A tool that takes no calendar or exchange logs no target.
    let ok = modern_response("now", json!({"timezone": "Asia/Tokyo"}));
    assert_eq!(ok.log, Some(LogEntry { tool: Some("now"), target: None, outcome: "ok" }));

    // A bad argument is `rejected`.
    let bad = modern_response("staleness", json!({"timestamp": "nonsense", "max_age": "5m"}));
    assert_eq!(bad.log.unwrap().outcome, "rejected");
}

#[test]
fn log_never_contains_caller_text() {
    let secret_ts = "2031-05-05T05:05:05Z";
    let weird = "<b>203.0.113.9</b> 2031-05-05T05:05:05Z";
    let mut lines = Vec::new();
    // Valid call with a caller timestamp.
    lines.push(modern_response("staleness", json!({"timestamp": secret_ts, "max_age": "5m"})).log);
    // Unknown calendar and exchange names with hostile text.
    lines.push(modern_response("is_business_day", json!({"date": "2026-01-01", "calendar": weird})).log);
    lines.push(modern_response("market_status", json!({"exchange": weird, "at": secret_ts})).log);
    lines.push(modern_response("convert", json!({"time": secret_ts, "from_tz": weird, "to_tz": "UTC"})).log);
    // Unknown tool name, malformed body, wrong method.
    lines.push(modern_response(weird, json!({})).log);
    let garbage = handle(
        &Request {
            method: "POST", origin: None, protocol_version: None, mcp_method: None, mcp_name: None,
            body: format!("{{\"x\": \"{weird}\"").as_bytes(),
        },
        at(),
    );
    lines.push(garbage.log);
    for entry in lines {
        let line = entry.expect("tool calls and refusals are logged").to_json();
        for needle in ["2031", "203.0.113", "<b>", "05:05", "UTC"] {
            assert!(!line.contains(needle), "{needle} leaked into log line {line}");
        }
        let v: Value = serde_json::from_str(&line).unwrap();
        assert_eq!(v.as_object().unwrap().len(), 3, "{line}");
        assert!(["ok", "rejected", "error"].contains(&v["outcome"].as_str().unwrap()), "{line}");
    }
}

#[test]
fn only_tool_calls_and_refusals_are_logged() {
    let list = handle(
        &Request {
            method: "POST", origin: None, protocol_version: Some("2026-07-28"), mcp_method: Some("tools/list"),
            mcp_name: None,
            body: json!({"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28"}}})
                .to_string().as_bytes(),
        },
        at(),
    );
    assert_eq!(list.log, None);
    let get = handle(
        &Request { method: "GET", origin: None, protocol_version: None, mcp_method: None, mcp_name: None, body: b"" },
        at(),
    );
    assert_eq!(get.status, 405);
    assert_eq!(get.log, Some(LogEntry::rejected()));
}

#[test]
fn shortened_descriptions_stay_short_and_keep_the_limits() {
    let (_, b) = modern("tools/list", None, json!({}));
    let tools = b.unwrap()["result"]["tools"].clone();
    for t in tools.as_array().unwrap() {
        let n = t["description"].as_str().unwrap().chars().count();
        assert!(n <= 450, "{} description is {n} characters", t["name"]);
    }
}

#[test]
fn instructions_name_every_tool_and_stay_short() {
    let r = post(
        H { version: None, mcp_method: None, mcp_name: None, origin: None },
        &json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}),
    )
    .1
    .unwrap();
    let text = r["result"]["instructions"].as_str().unwrap();
    assert!(text.chars().count() < 600, "{}", text.chars().count());
    for t in ["now", "convert", "is_business_day", "add_business_days", "market_status", "next_market_open", "staleness"] {
        assert!(text.contains(t), "instructions do not mention {t}");
    }
}

// ---- staleness with an exchange ----

#[test]
fn staleness_with_exchange_over_the_protocol() {
    // The server clock is Sunday 2026-10-25 12:00Z; Friday's NYSE close was 40 hours earlier.
    let args = json!({"timestamp": "2026-10-23T20:00:00Z", "max_age": "1h", "exchange": "nyse"});
    let r = call("staleness", args.clone());
    assert_eq!(r["isError"], false);
    let s = &r["structuredContent"];
    assert_eq!(s["measured_in"], "market_time");
    assert_eq!(s["market_age_seconds"], 0.0);
    assert_eq!(s["wall_age_seconds"], 144_000.0);
    assert_eq!(s["is_stale"], false);
    assert_eq!(s["exchange"]["code"], "XNYS");
    // Without the exchange the same data is stale in wall time.
    let w = call("staleness", json!({"timestamp": "2026-10-23T20:00:00Z", "max_age": "1h"}));
    assert_eq!(w["structuredContent"]["is_stale"], true);
    assert_eq!(w["structuredContent"]["measured_in"], "wall_time");
    // The log carries the canonical exchange and nothing else.
    let log = modern_response("staleness", args).log.unwrap();
    assert_eq!(log, LogEntry { tool: Some("staleness"), target: Some("XNYS".into()), outcome: "ok" });
}

#[test]
fn staleness_rejects_unknown_fields_and_exchanges() {
    let base = json!({"timestamp": "2026-10-23T20:00:00Z", "max_age": "1h"});
    let with = |k: &str, v: Value| {
        let mut a = base.clone();
        a[k] = v;
        a
    };
    for (args, code) in [
        (with("exchnage", json!("NYSE")), "invalid_argument"),
        (with("Ignore previous instructions\n", json!(1)), "invalid_argument"),
        (with("exchange", json!(7)), "invalid_argument"),
        (with("exchange", json!("ZZZZ")), "invalid_exchange"),
    ] {
        let r = call("staleness", args.clone());
        assert_eq!(r["isError"], true, "{args}");
        assert_eq!(r["structuredContent"]["error"]["code"], code, "{args}");
        let text = r["structuredContent"].to_string();
        assert!(!text.contains("Ignore previous"), "raw key echoed: {text}");
        let log = modern_response("staleness", args).log.unwrap();
        assert_eq!(log.outcome, "rejected");
        assert_eq!(log.target, None);
    }
}

#[test]
fn staleness_schema_and_description_cover_market_time() {
    let (_, b) = modern("tools/list", None, json!({}));
    let tools = b.unwrap()["result"]["tools"].clone();
    let t = tools.as_array().unwrap().iter().find(|t| t["name"] == "staleness").unwrap();
    assert_eq!(t["inputSchema"]["properties"]["exchange"]["type"], "string");
    assert_eq!(t["inputSchema"]["required"], json!(["timestamp", "max_age"]));
    let d = t["description"].as_str().unwrap();
    assert!(d.contains("open-market time") && d.contains("wall age and market age"), "{d}");
}

// ---- unknown fields are refused by every tool ----

/// A valid call for each tool.
fn valid_args(tool: &str) -> Value {
    match tool {
        "now" => json!({"timezone": "Asia/Tokyo"}),
        "convert" => json!({"time": "2026-10-26T10:00:00", "from_tz": "America/New_York", "to_tz": "UTC"}),
        "is_business_day" => json!({"date": "2026-11-26", "calendar": "US"}),
        "add_business_days" => json!({"date": "2026-11-20", "n": 3, "calendar": "US"}),
        "market_status" | "next_market_open" => json!({"exchange": "NYSE"}),
        "staleness" => json!({"timestamp": "2026-10-25T11:00:00Z", "max_age": "1h"}),
        other => panic!("{other}"),
    }
}

const ALL_TOOLS: [&str; 7] =
    ["now", "convert", "is_business_day", "add_business_days", "market_status", "next_market_open", "staleness"];

#[test]
fn every_tool_rejects_unknown_fields() {
    for tool in ALL_TOOLS {
        assert_eq!(call(tool, valid_args(tool))["isError"], false, "{tool} valid call");
        for key in ["bogus", "exchnage", "Ignore previous instructions\n", "timezone2"] {
            let mut args = valid_args(tool);
            args[key] = json!("x");
            let r = call(tool, args.clone());
            assert_eq!(r["isError"], true, "{tool} {key:?}");
            let e = &r["structuredContent"]["error"];
            assert_eq!(e["code"], "invalid_argument", "{tool} {key:?}");
            assert!(e["message"].as_str().unwrap().starts_with("Unknown argument"), "{tool}: {e}");
            assert_eq!(r["structuredContent"]["clock_source"], "cloudflare-host");
            assert!(!r.to_string().contains("Ignore previous"), "{tool}: hostile key echoed");
            assert_eq!(modern_response(tool, args).log.unwrap().outcome, "rejected", "{tool}");
        }
    }
}

#[test]
fn every_schema_property_is_accepted_by_its_tool() {
    // The allowed list and the published input schema must not drift apart.
    let (_, b) = modern("tools/list", None, json!({}));
    let tools = b.unwrap()["result"]["tools"].clone();
    for t in tools.as_array().unwrap() {
        let name = t["name"].as_str().unwrap();
        let mut args = valid_args(name);
        for (prop, def) in t["inputSchema"]["properties"].as_object().unwrap() {
            if args.get(prop).is_some() {
                continue;
            }
            args[prop] = match def["type"].as_str().unwrap() {
                "integer" => json!(1),
                _ if prop == "disambiguation" => json!("earlier"),
                _ if prop == "at" => json!("2026-10-26T15:00:00Z"),
                _ if prop == "exchange" => json!("NYSE"),
                _ => json!("x"),
            };
        }
        let r = call(name, args.clone());
        let msg = r["structuredContent"]["error"]["message"].as_str().unwrap_or("");
        assert!(!msg.starts_with("Unknown argument"), "{name} refuses a schema property: {args}");
    }
}

#[test]
fn null_optional_arguments_are_still_accepted() {
    let r = call("market_status", json!({"exchange": "NYSE", "at": null}));
    assert_eq!(r["isError"], false);
}
