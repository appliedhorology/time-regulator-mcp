//! Minimal stateless MCP over Streamable HTTP (JSON-RPC).
//!
//! Serves the modern revision (2026-07-28, per-request metadata, no session)
//! and the legacy initialize-based revisions without issuing sessions.

use crate::{calendars, convert, markets, meta, now, safe_echo, staleness, Disambiguation, ToolError};
use base64::Engine;
use jiff::Timestamp;
use serde_json::{json, Map, Value};

pub const MODERN_VERSION: &str = "2026-07-28";
pub const LEGACY_VERSIONS: [&str; 3] = ["2025-11-25", "2025-06-18", "2025-03-26"];
pub const MAX_BODY_BYTES: usize = 16 * 1024;

const SERVER_NAME: &str = "time-regulator-mcp";
const SERVER_VERSION: &str = env!("CARGO_PKG_VERSION");
const INSTRUCTIONS: &str = "Time you can audit. Tools: now (current time in a timezone), convert (between timezones, DST-aware), is_business_day and add_business_days (weekends and national holidays for US, CA, GB, EU states, or an exchange), market_status and next_market_open (NYSE, NASDAQ, Euronext, LSE, Xetra, TSX; regular sessions), staleness (is a timestamp older than max_age, in wall time or an exchange's open-market time). Use them instead of guessing. Results name the rule used, the data versions, and whether the answer is confirmed or projected.";

const META_VERSION: &str = "io.modelcontextprotocol/protocolVersion";

pub struct Request<'a> {
    pub method: &'a str,
    pub origin: Option<&'a str>,
    pub protocol_version: Option<&'a str>,
    pub mcp_method: Option<&'a str>,
    pub mcp_name: Option<&'a str>,
    pub body: &'a [u8],
}

pub struct Response {
    pub status: u16,
    pub body: Option<Value>,
    pub allow: Option<&'static str>,
    /// Seconds for a `Retry-After` header (429 only).
    pub retry_after: Option<u32>,
    /// What to write to the log, if anything. See [`LogEntry`].
    pub log: Option<LogEntry>,
}

/// The only things ever logged: which tool, which calendar or exchange, and how it
/// went. Never request bodies, arguments, timestamps from the caller, headers or IPs.
/// `tool` is one of our fixed tool names and `target` is the canonical code of a
/// calendar or exchange we resolved, so no caller text can reach the log.
#[derive(Debug, Clone, PartialEq)]
pub struct LogEntry {
    pub tool: Option<&'static str>,
    pub target: Option<String>,
    /// `ok`, `rejected` (refused or invalid request) or `error` (our failure).
    pub outcome: &'static str,
}

impl LogEntry {
    pub fn rejected() -> Self {
        Self { tool: None, target: None, outcome: "rejected" }
    }
    pub fn error() -> Self {
        Self { tool: None, target: None, outcome: "error" }
    }
    pub fn to_json(&self) -> String {
        json!({ "tool": self.tool, "target": self.target, "outcome": self.outcome }).to_string()
    }
}

pub const RETRY_AFTER_SECONDS: u32 = 60;

impl Response {
    fn json(status: u16, body: Value) -> Self {
        let refused = status >= 400 || body.get("error").is_some();
        Self { status, body: Some(body), allow: None, retry_after: None, log: refused.then(LogEntry::rejected) }
    }
    fn empty(status: u16) -> Self {
        Self { status, body: None, allow: None, retry_after: None, log: (status >= 400).then(LogEntry::rejected) }
    }
}

/// The answer when a caller is over the rate limit. The Worker sends it before it
/// reads the body, so a limited caller costs almost nothing.
pub fn rate_limited() -> Response {
    let mut r = Response::json(
        429,
        rpc_error(
            Value::Null,
            -32029,
            "Too many requests. Wait and retry.",
            Some(json!({ "retry_after_seconds": RETRY_AFTER_SECONDS })),
        ),
    );
    r.retry_after = Some(RETRY_AFTER_SECONDS);
    r
}

/// Browsers send `Origin`; reject anything outside this list (DNS rebinding guard).
/// Requests without an `Origin` header (non-browser clients) are allowed.
pub fn origin_allowed(origin: &str) -> bool {
    let Some((scheme, rest)) = origin.split_once("://") else { return false };
    let host = rest.split(':').next().unwrap_or("");
    match scheme {
        "https" => {
            host == "claude.ai"
                || host == "appliedhorology.com"
                || host.ends_with(".appliedhorology.com")
        }
        "http" => matches!(host, "localhost" | "127.0.0.1"),
        _ => false,
    }
}

fn rpc_error(id: Value, code: i64, message: &str, data: Option<Value>) -> Value {
    let mut e = json!({ "code": code, "message": message });
    if let Some(d) = data {
        e["data"] = d;
    }
    json!({ "jsonrpc": "2.0", "id": id, "error": e })
}

fn header_mismatch(id: Value, msg: &str) -> Response {
    Response::json(400, rpc_error(id, -32020, &format!("Header mismatch: {msg}"), None))
}

fn decode_header_value(v: &str) -> Option<String> {
    match v.strip_prefix("=?base64?").and_then(|r| r.strip_suffix("?=")) {
        Some(b) => {
            let bytes = base64::engine::general_purpose::STANDARD.decode(b).ok()?;
            String::from_utf8(bytes).ok()
        }
        None => Some(v.to_string()),
    }
}

pub fn handle(req: &Request, at: Timestamp) -> Response {
    if let Some(o) = req.origin {
        if !origin_allowed(o) {
            return Response::json(403, rpc_error(Value::Null, -32600, "Origin not allowed", None));
        }
    }
    if req.method != "POST" {
        return Response { status: 405, body: None, allow: Some("POST, OPTIONS"), retry_after: None, log: Some(LogEntry::rejected()) };
    }
    if req.body.len() > MAX_BODY_BYTES {
        return Response::json(413, rpc_error(Value::Null, -32600, "Request body too large", None));
    }
    let Ok(msg) = serde_json::from_slice::<Value>(req.body) else {
        return Response::json(400, rpc_error(Value::Null, -32700, "Parse error", None));
    };
    let Some(obj) = msg.as_object() else {
        return Response::json(
            400,
            rpc_error(Value::Null, -32600, "Body must be a single JSON-RPC object; batches are not supported", None),
        );
    };
    let Some(method) = obj.get("method").and_then(Value::as_str) else {
        return Response::json(400, rpc_error(Value::Null, -32600, "Invalid request: missing method", None));
    };
    if obj.get("jsonrpc").and_then(Value::as_str) != Some("2.0") {
        return Response::json(400, rpc_error(Value::Null, -32600, "Invalid request: jsonrpc must be 2.0", None));
    }

    // Notifications have no id: accept and return nothing.
    let id = match obj.get("id") {
        None => return Response::empty(202),
        Some(v @ (Value::String(_) | Value::Number(_))) => v.clone(),
        Some(_) => return Response::json(400, rpc_error(Value::Null, -32600, "Invalid request: id must be a string or number", None)),
    };
    let params = obj.get("params").and_then(Value::as_object);

    // Pick the era from the version header (and body metadata).
    let body_version = params
        .and_then(|p| p.get("_meta"))
        .and_then(|m| m.get(META_VERSION))
        .and_then(Value::as_str);

    let header_version = req.protocol_version;
    let modern = match header_version {
        Some(MODERN_VERSION) => true,
        Some(v) if LEGACY_VERSIONS.contains(&v) => false,
        None if method == "initialize" => false,
        None if body_version == Some(MODERN_VERSION) => {
            return header_mismatch(id, "MCP-Protocol-Version header is missing");
        }
        None => false, // pre-2025-06-18 clients omit the header
        Some(other) => {
            let mut all = vec![MODERN_VERSION];
            all.extend(LEGACY_VERSIONS);
            let mut data = json!({ "supported": all });
            let echoed = safe_echo(other);
            if echoed != "<invalid>" {
                data["requested"] = json!(echoed);
            }
            return Response::json(400, rpc_error(id, -32022, "Unsupported protocol version", Some(data)));
        }
    };

    if modern {
        if body_version != Some(MODERN_VERSION) {
            return header_mismatch(id, "_meta protocolVersion is missing or does not match the MCP-Protocol-Version header");
        }
        if req.mcp_method != Some(method) {
            return header_mismatch(id, "Mcp-Method header is missing or does not match the request method");
        }
        if method == "tools/call" {
            let body_name = params.and_then(|p| p.get("name")).and_then(Value::as_str);
            let header_name = req.mcp_name.and_then(decode_header_value);
            if body_name.is_none() || header_name.as_deref() != body_name {
                return header_mismatch(id, "Mcp-Name header is missing or does not match params.name");
            }
        }
    }

    dispatch(id, method, params, modern, at)
}

fn dispatch(id: Value, method: &str, params: Option<&Map<String, Value>>, modern: bool, at: Timestamp) -> Response {
    let ok = |mut result: Value| {
        if modern {
            result["resultType"] = json!("complete");
        }
        Response::json(200, json!({ "jsonrpc": "2.0", "id": id.clone(), "result": result }))
    };
    match method {
        "initialize" if !modern => {
            let asked = params.and_then(|p| p.get("protocolVersion")).and_then(Value::as_str);
            let version = match asked {
                Some(v) if LEGACY_VERSIONS.contains(&v) => v,
                _ => LEGACY_VERSIONS[0],
            };
            ok(json!({
                "protocolVersion": version,
                "capabilities": { "tools": { "listChanged": false } },
                "serverInfo": { "name": SERVER_NAME, "version": SERVER_VERSION },
                "instructions": INSTRUCTIONS,
            }))
        }
        "server/discover" if modern => ok(json!({
            "supportedVersions": [MODERN_VERSION],
            "capabilities": { "tools": {} },
            "_meta": { "io.modelcontextprotocol/serverInfo": { "name": SERVER_NAME, "version": SERVER_VERSION } },
            "instructions": INSTRUCTIONS,
            "ttlMs": 3_600_000,
            "cacheScope": "public",
        })),
        "ping" if !modern => ok(json!({})),
        "tools/list" => ok(json!({ "tools": tool_definitions() })),
        "tools/call" => {
            let name = params.and_then(|p| p.get("name")).and_then(Value::as_str).unwrap_or("");
            let args = match params.and_then(|p| p.get("arguments")) {
                None => Map::new(),
                Some(Value::Object(m)) => m.clone(),
                Some(_) => {
                    return Response::json(200, rpc_error(id, -32602, "arguments must be an object", None));
                }
            };
            match call_tool(name, &args, at) {
                Some((result, log)) => {
                    let mut r = ok(result);
                    r.log = Some(log);
                    r
                }
                None => Response::json(200, rpc_error(id, -32602, "Unknown tool. Available tools: now, convert, is_business_day, add_business_days, market_status, next_market_open, staleness", None)),
            }
        }
        _ => {
            let status = if modern { 404 } else { 200 };
            Response::json(status, rpc_error(id, -32601, "Method not found", None))
        }
    }
}

fn tool_definitions() -> Value {
    json!([
        {
            "name": "now",
            "title": "Current time",
            "description": "Current time in an IANA timezone, from the host clock, with UTC offset, abbreviation and DST flag. Use it instead of guessing.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "timezone": { "type": "string", "description": "IANA timezone name, for example America/New_York, Europe/London or UTC.", "maxLength": 64 }
                },
                "required": ["timezone"],
                "additionalProperties": false
            },
            "annotations": { "title": "Current time", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": false, "openWorldHint": false }
        },
        {
            "name": "convert",
            "title": "Convert time between timezones",
            "description": "Convert a time between IANA timezones with correct DST. A nonexistent (gap) or repeated (overlap) wall time is rejected with both candidates unless `disambiguation` is set. Candidates give `read_with_offset` and `read_with_abbreviation`. `earlier` and `later` are instants on the UTC timeline, not wall-clock readings.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "time": { "type": "string", "description": "ISO 8601 date and time. Without an offset (2026-03-08T02:30:00) it is wall time in from_tz. With an offset or Z it must match from_tz at that instant.", "maxLength": 64 },
                    "from_tz": { "type": "string", "description": "IANA timezone of the input time.", "maxLength": 64 },
                    "to_tz": { "type": "string", "description": "IANA timezone to convert to.", "maxLength": 64 },
                    "disambiguation": { "type": "string", "enum": ["reject", "earlier", "later"], "description": "How to resolve a DST gap or overlap. `reject` (default) returns an error. `earlier` and `later` pick the earlier or later of the two candidate instants (by UTC time, not by wall clock)." }
                },
                "required": ["time", "from_tz", "to_tz"],
                "additionalProperties": false
            },
            "annotations": { "title": "Convert time between timezones", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": false }
        },
        {
            "name": "is_business_day",
            "title": "Is it a business day",
            "description": "Whether a date is a business day (country calendar: US, CA, GB, EU states) or a trading day (exchange: NYSE, NASDAQ, Euronext, LSE, Xetra, TSX). They differ, e.g. Good Friday. Returns is_business_day or is_trading_day, plus day_type, reason and holiday name. National holidays only (GB England and Wales, CA Ontario). Covers 1990-2040. Future dates are `projected`.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "date": { "type": "string", "description": "Calendar date, YYYY-MM-DD.", "maxLength": 10 },
                    "calendar": { "type": "string", "description": "US, CA, GB, an EU member state code such as DE or FR, or an exchange such as NYSE, XPAR or XLON.", "maxLength": 16 }
                },
                "required": ["date", "calendar"],
                "additionalProperties": false
            },
            "annotations": { "title": "Is it a business day", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": false }
        },
        {
            "name": "add_business_days",
            "title": "Add business days",
            "description": "Move a date by n business days on a country calendar, or n trading days on an exchange calendar (day_type says which), skipping weekends and holidays and naming those skipped. The start date is not counted; n may be negative; n=0 returns the date. |n| is at most 3650 and the result must fall in 1990-2040. Calendars as in is_business_day. Results after today are `projected`.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "date": { "type": "string", "description": "Start date, YYYY-MM-DD.", "maxLength": 10 },
                    "n": { "type": "integer", "description": "Business days to add. Negative goes back.", "minimum": -3650, "maximum": 3650 },
                    "calendar": { "type": "string", "description": "US, CA, GB, an EU member state code such as DE or FR, or an exchange such as NYSE, XPAR or XLON.", "maxLength": 16 }
                },
                "required": ["date", "n", "calendar"],
                "additionalProperties": false
            },
            "annotations": { "title": "Add business days", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": false }
        },
        {
            "name": "market_status",
            "title": "Market open or closed",
            "description": "Whether an exchange is open now or at an optional instant. Returns open or closed, the reason (weekend, holiday, before open, after close), today's session in UTC and local time, early closes, and the next open or close. Regular session only; pre-market and after-hours are not modeled. The open instant is included, the close excluded.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "exchange": { "type": "string", "description": "An exchange code or alias, e.g. NYSE, NASDAQ, XPAR, PARIS, XLON, LSE, XETR, XETRA, XTSE, TSX.", "maxLength": 16 },
                    "at": { "type": "string", "description": "Optional instant to check, ISO 8601 with a UTC offset (2026-11-27T15:00:00Z). Defaults to now.", "maxLength": 64 }
                },
                "required": ["exchange"],
                "additionalProperties": false
            },
            "annotations": { "title": "Market open or closed", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": false, "openWorldHint": false }
        },
        {
            "name": "next_market_open",
            "title": "Next market open",
            "description": "The next time an exchange opens, strictly after now or an optional instant, in UTC and local time, with holidays skipped and whether that session closes early. Regular session only.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "exchange": { "type": "string", "description": "An exchange code or alias, e.g. NYSE, NASDAQ, XPAR, PARIS, XLON, LSE, XETR, XETRA, XTSE, TSX.", "maxLength": 16 },
                    "at": { "type": "string", "description": "Optional instant to search after, ISO 8601 with a UTC offset. Defaults to now.", "maxLength": 64 }
                },
                "required": ["exchange"],
                "additionalProperties": false
            },
            "annotations": { "title": "Next market open", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": false, "openWorldHint": false }
        },
        {
            "name": "staleness",
            "title": "Is this data stale",
            "description": "Whether a timestamp is older than max_age by the host clock. Stale means strictly older than max_age. With `exchange`, age counts only open-market time on that exchange (holidays, early closes and session hours; regular sessions only) and the result gives both wall age and market age. Returns the age, the margin, and flags future timestamps (clock skew).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "timestamp": { "type": "string", "description": "ISO 8601 instant with a UTC offset, for example 2026-03-08T07:30:00Z.", "maxLength": 64 },
                    "max_age": { "type": "string", "description": "Longest acceptable age: ISO 8601 duration (PT15M, P1D, P2W) or short form (90s, 15m, 2h, 1d, 1h30m). 1 second to 3660 days.", "maxLength": 32 },
                    "exchange": { "type": "string", "description": "Optional exchange code or alias, e.g. NYSE, XPAR, XLON, XTSE. When given, age counts only open-market time on that exchange and max_age is compared to that. The timestamp must then be within 400 days of now.", "maxLength": 16 }
                },
                "required": ["timestamp", "max_age"],
                "additionalProperties": false
            },
            "annotations": { "title": "Is this data stale", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": false, "openWorldHint": false }
        }
    ])
}

fn str_arg<'a>(args: &'a Map<String, Value>, key: &str) -> Result<&'a str, ToolError> {
    match args.get(key) {
        Some(Value::String(s)) => Ok(s),
        _ => Err(ToolError {
            code: "invalid_argument",
            message: format!("Argument '{key}' is required and must be a string."),
            summary: None,
            details: Value::Null,
        }),
    }
}

fn opt_str_arg<'a>(args: &'a Map<String, Value>, key: &str) -> Result<Option<&'a str>, ToolError> {
    match args.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) => Ok(Some(s)),
        _ => Err(ToolError {
            code: "invalid_argument",
            message: format!("Argument '{key}' must be a string."),
            summary: None,
            details: Value::Null,
        }),
    }
}

/// Refuse arguments the tool does not define, so a misspelled option is an error and not
/// silently ignored. The name is echoed only if it is short and plain (see `safe_echo`).
fn reject_unknown_args(args: &Map<String, Value>, allowed: &[&str]) -> Result<(), ToolError> {
    match args.keys().find(|k| !allowed.contains(&k.as_str())) {
        None => Ok(()),
        Some(k) => Err(ToolError {
            code: "invalid_argument",
            message: format!("Unknown argument '{}'. Allowed arguments: {}.", safe_echo(k), allowed.join(", ")),
            summary: None,
            details: Value::Null,
        }),
    }
}

fn int_arg(args: &Map<String, Value>, key: &str) -> Result<i64, ToolError> {
    match args.get(key).and_then(Value::as_i64) {
        Some(n) => Ok(n),
        None => Err(ToolError {
            code: "invalid_argument",
            message: format!("Argument '{key}' is required and must be an integer."),
            summary: None,
            details: Value::Null,
        }),
    }
}

const TOOL_NAMES: [&str; 7] =
    ["now", "convert", "is_business_day", "add_business_days", "market_status", "next_market_open", "staleness"];

/// Canonical code of the calendar or exchange a call used, if it resolves. Both
/// loaders cache, so this is a lookup after a successful call. Unknown input gives
/// None; the caller's text is never kept.
fn log_target(name: &str, args: &Map<String, Value>) -> Option<String> {
    match name {
        "is_business_day" | "add_business_days" => {
            let raw = args.get("calendar")?.as_str()?;
            calendars::load(raw, "calendar").ok().map(|c| c.code.clone())
        }
        "market_status" | "next_market_open" | "staleness" => {
            let raw = args.get("exchange")?.as_str()?;
            markets::load(raw).ok().map(|e| e.code.clone())
        }
        _ => None,
    }
}

/// The arguments each tool defines (the same names as its input schema).
fn allowed_args(tool: &str) -> &'static [&'static str] {
    match tool {
        "now" => &["timezone"],
        "convert" => &["time", "from_tz", "to_tz", "disambiguation"],
        "is_business_day" => &["date", "calendar"],
        "add_business_days" => &["date", "n", "calendar"],
        "market_status" | "next_market_open" => &["exchange", "at"],
        _ => &["timestamp", "max_age", "exchange"], // staleness
    }
}

fn call_tool(name: &str, args: &Map<String, Value>, at: Timestamp) -> Option<(Value, LogEntry)> {
    let tool = *TOOL_NAMES.iter().find(|t| **t == name)?;
    // Every tool refuses arguments it does not define, with the same error.
    let result = if let Err(e) = reject_unknown_args(args, allowed_args(tool)) {
        Err(e)
    } else {
        match name {
            "is_business_day" => str_arg(args, "date").and_then(|d| calendars::is_business_day(d, str_arg(args, "calendar")?, at)),
            "add_business_days" => (|| {
                calendars::add_business_days(str_arg(args, "date")?, int_arg(args, "n")?, str_arg(args, "calendar")?, at)
            })(),
            "market_status" => (|| markets::market_status(str_arg(args, "exchange")?, opt_str_arg(args, "at")?, at))(),
            "next_market_open" => (|| markets::next_market_open(str_arg(args, "exchange")?, opt_str_arg(args, "at")?, at))(),
            "staleness" => (|| {
                let (timestamp, max_age) = (str_arg(args, "timestamp")?, str_arg(args, "max_age")?);
                match opt_str_arg(args, "exchange")? {
                    Some(exchange) => staleness::staleness_market(timestamp, max_age, exchange, at),
                    None => staleness::staleness(timestamp, max_age, at),
                }
            })(),
            "now" => str_arg(args, "timezone").and_then(|tz| now(tz, at)),
            "convert" => (|| {
                let time = str_arg(args, "time")?;
                let from = str_arg(args, "from_tz")?;
                let to = str_arg(args, "to_tz")?;
                let d = match args.get("disambiguation") {
                    None | Some(Value::Null) => Disambiguation::Reject,
                    Some(Value::String(s)) => Disambiguation::parse(s)?,
                    Some(_) => return Err(ToolError {
                        code: "invalid_argument",
                        message: "disambiguation must be one of: reject, earlier, later.".into(),
                        summary: None,
                        details: Value::Null,
                    }),
                };
                convert(time, from, to, d, at)
            })(),
            _ => return None,
        }
    };
    let outcome = match &result {
        Ok(_) => "ok",
        Err(e) if e.code == "internal_error" => "error",
        Err(_) => "rejected",
    };
    let log = LogEntry { tool: Some(tool), target: log_target(name, args), outcome };
    Some((match result {
        Ok(v) => tool_result(v, false),
        Err(e) => {
            let mut err = json!({ "code": e.code, "message": e.message });
            if let Some(summary) = e.summary {
                err["summary"] = json!(summary);
            }
            if !e.details.is_null() {
                err["details"] = e.details;
            }
            let mut body = json!({ "status": "error", "error": err });
            if let (Some(b), Value::Object(m)) = (body.as_object_mut(), meta(at)) {
                b.extend(m);
            }
            tool_result(body, true)
        }
    }, log))
}

fn tool_result(structured: Value, is_error: bool) -> Value {
    json!({
        "content": [{ "type": "text", "text": structured.to_string() }],
        "structuredContent": structured,
        "isError": is_error,
    })
}
