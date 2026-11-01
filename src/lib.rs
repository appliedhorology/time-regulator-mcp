use jiff::Timestamp;
use trm_core::mcp::{self, Request as McpRequest};
use worker::*;

const ALLOWED_HEADERS: &str =
    "content-type, accept, mcp-protocol-version, mcp-method, mcp-name, authorization";

fn with_cors(headers: Headers, origin: Option<&str>) -> Headers {
    if let Some(o) = origin {
        if mcp::origin_allowed(o) {
            let _ = headers.set("Access-Control-Allow-Origin", o);
            let _ = headers.set("Access-Control-Allow-Methods", "POST, OPTIONS");
            let _ = headers.set("Access-Control-Allow-Headers", ALLOWED_HEADERS);
            let _ = headers.set("Vary", "Origin");
        }
    }
    headers
}

#[event(fetch)]
async fn fetch(mut req: worker::Request, env: Env, _ctx: Context) -> Result<worker::Response> {
    let url = req.url()?;
    let origin = req.headers().get("origin")?;
    let method = req.method().to_string();

    match url.path() {
        "/mcp" => {}
        "/" => {
            let h = Headers::new();
            h.set("Content-Type", "text/plain; charset=utf-8")?;
            return Ok(worker::Response::ok(
                "time-regulator-mcp: time you can audit, for AI agents.\nMCP endpoint: POST /mcp\n",
            )?
            .with_headers(h));
        }
        _ => return worker::Response::error("Not found", 404),
    }

    if method == "OPTIONS" {
        let allowed = origin.as_deref().map(mcp::origin_allowed).unwrap_or(true);
        let status = if allowed { 204 } else { 403 };
        return Ok(worker::Response::empty()?
            .with_status(status)
            .with_headers(with_cors(Headers::new(), origin.as_deref())));
    }

    // Per-IP limit (600 requests a minute, set in wrangler.jsonc). The address is only
    // handed to the limiter as its key; it is never logged or stored. If the binding
    // is missing or the limiter itself fails, the request goes through.
    if let Some(ip) = req.headers().get("cf-connecting-ip")? {
        if let Ok(limiter) = env.rate_limiter("RATE_LIMITER") {
            if matches!(limiter.limit(ip).await, Ok(o) if !o.success) {
                return respond(mcp::rate_limited(), origin.as_deref());
            }
        }
    }

    let body = if method == "POST" { req.bytes().await? } else { Vec::new() };
    let h = req.headers();
    let version = h.get("mcp-protocol-version")?;
    let mcp_method = h.get("mcp-method")?;
    let mcp_name = h.get("mcp-name")?;

    // Host clock through the JS runtime: Date.now() in milliseconds.
    let at = Timestamp::from_millisecond(Date::now().as_millis() as i64)
        .map_err(|_| Error::RustError("host clock out of range".into()))?;

    let out = mcp::handle(
        &McpRequest {
            method: &method,
            origin: origin.as_deref(),
            protocol_version: version.as_deref(),
            mcp_method: mcp_method.as_deref(),
            mcp_name: mcp_name.as_deref(),
            body: &body,
        },
        at,
    );

    respond(out, origin.as_deref())
}

fn respond(out: mcp::Response, origin: Option<&str>) -> Result<worker::Response> {
    // Tool name, calendar or exchange, and outcome only. See mcp::LogEntry.
    if let Some(entry) = &out.log {
        console_log!("{}", entry.to_json());
    }
    let headers = with_cors(Headers::new(), origin);
    headers.set("Cache-Control", "no-store")?;
    if let Some(allow) = out.allow {
        headers.set("Allow", allow)?;
    }
    if let Some(secs) = out.retry_after {
        headers.set("Retry-After", &secs.to_string())?;
    }
    match out.body {
        Some(v) => {
            headers.set("Content-Type", "application/json")?;
            Ok(worker::Response::from_bytes(v.to_string().into_bytes())?
                .with_status(out.status)
                .with_headers(headers))
        }
        None => Ok(worker::Response::empty()?.with_status(out.status).with_headers(headers)),
    }
}
