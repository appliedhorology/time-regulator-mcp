//! Minimal stateless MCP over Streamable HTTP (JSON-RPC).
//!
//! Serves the modern revision (2026-07-28, per-request metadata, no session)
//! and the legacy initialize-based revisions without issuing sessions.

use crate::{convert, meta, now, safe_echo, Disambiguation, ToolError};
use base64::Engine;
use jiff::Timestamp;
use serde_json::{json, Map, Value};

pub const MODERN_VERSION: &str = "2026-07-28";
pub const LEGACY_VERSIONS: [&str; 3] = ["2025-11-25", "2025-06-18", "2025-03-26"];
pub const MAX_BODY_BYTES: usize = 16 * 1024;

const SERVER_NAME: &str = "time-regulator-mcp";
const SERVER_VERSION: &str = env!("CARGO_PKG_VERSION");
const INSTRUCTIONS: &str = "Time you can audit. Use `now` for the current time in a timezone and `convert` to convert a time between IANA timezones with DST handled. Every result names the rule used, the tzdata version, and whether the answer is confirmed or projected.";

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
}

impl Response {
    fn json(status: u16, body: Value) -> Self {
        Self { status, body: Some(body), allow: None }
    }
    fn empty(status: u16) -> Self {
        Self { status, body: None, allow: None }
    }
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
        return Response { status: 405, body: None, allow: Some("POST, OPTIONS") };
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
                Some(result) => ok(result),
                None => Response::json(200, rpc_error(id, -32602, "Unknown tool. Available tools: now, convert", None)),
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
            "description": "Current date and time in an IANA timezone, from the host clock, with UTC offset, abbreviation and DST flag. Use this instead of guessing the time.",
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
            "description": "Convert a time from one IANA timezone to another with correct DST. A wall time that does not exist (DST gap) or happens twice (DST overlap) is rejected with both candidate instants, unless `disambiguation` is set. Each candidate gives `read_with_offset` and `read_with_abbreviation`, the offset used to read the wall time into that instant. `earlier` and `later` are instants on the UTC timeline, not wall-clock readings.",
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

fn call_tool(name: &str, args: &Map<String, Value>, at: Timestamp) -> Option<Value> {
    let result = match name {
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
    };
    Some(match result {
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
    })
}

fn tool_result(structured: Value, is_error: bool) -> Value {
    json!({
        "content": [{ "type": "text", "text": structured.to_string() }],
        "structuredContent": structured,
        "isError": is_error,
    })
}
