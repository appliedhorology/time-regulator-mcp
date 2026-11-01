//! Data staleness: how old a timestamp is against the host clock.

use crate::{calendars, check_year, fmt_utc, markets, meta, meta_with, year_of, ToolError};
use jiff::Timestamp;
use serde_json::{json, Value};

const MAX_LEN: usize = 64;
/// Longest max_age accepted: 3660 days.
pub const MAX_AGE_SECONDS: i64 = 3660 * 86_400;

/// Parse an RFC 3339 instant. An explicit offset (`Z` or `+HH:MM`) is required,
/// because a bare local time has no single meaning.
pub(crate) fn parse_instant(field: &str, s: &str) -> Result<Timestamp, ToolError> {
    let bad = |why: &str| {
        ToolError::new(
            "invalid_timestamp",
            format!("{field} must be an ISO 8601 instant with a UTC offset, for example 2026-03-08T07:30:00Z or 2026-03-08T02:30:00-05:00. {why}"),
        )
    };
    let b = s.as_bytes();
    if s.len() < 17 || s.len() > MAX_LEN || !s.is_ascii() {
        return Err(bad(""));
    }
    if !s.chars().all(|c| c.is_ascii_digit() || matches!(c, '-' | ':' | 'T' | 't' | 'Z' | 'z' | '.' | '+' | ' ')) {
        return Err(bad(""));
    }
    let n = b.len();
    let has_offset = matches!(b[n - 1], b'Z' | b'z')
        || (n >= 6 && matches!(b[n - 6], b'+' | b'-') && b[n - 3] == b':');
    if !has_offset {
        return Err(bad("No offset was given."));
    }
    let ts: Timestamp = s.parse().map_err(|_| bad(""))?;
    check_year(year_of(ts))?;
    Ok(ts)
}

/// Parse an ISO 8601 duration (`PT15M`, `P1DT2H`, `P2W`) or a short form
/// (`15m`, `2h`, `1d`, `90s`, `1h30m`). Years and months are rejected: their length varies.
pub fn parse_duration(s: &str) -> Result<i64, ToolError> {
    let bad = || {
        ToolError::new(
            "invalid_duration",
            "max_age must be a duration like PT15M, P1D, 15m, 2h or 1h30m (units s, m, h, d, w; at least 1 second, at most 3660 days).",
        )
    };
    if s.is_empty() || s.len() > 32 || !s.is_ascii() {
        return Err(bad());
    }
    let up = s.to_ascii_uppercase();
    let mut total: i64 = 0;
    let mut any = false;
    let mut num: Option<i64> = None;

    if let Some(rest) = up.strip_prefix('P') {
        // ISO form: date part has D and W, time part (after T) has H, M, S.
        let mut in_time = false;
        for c in rest.chars() {
            match c {
                '0'..='9' => {
                    let v = num.unwrap_or(0).checked_mul(10).and_then(|x| x.checked_add(c as i64 - '0' as i64)).ok_or_else(bad)?;
                    if v > 1_000_000_000 {
                        return Err(bad());
                    }
                    num = Some(v);
                }
                'T' if !in_time && num.is_none() => in_time = true,
                'W' | 'D' | 'H' | 'M' | 'S' => {
                    let v = num.take().ok_or_else(bad)?;
                    let unit = match (c, in_time) {
                        ('W', false) => 604_800,
                        ('D', false) => 86_400,
                        ('H', true) => 3_600,
                        ('M', true) => 60,
                        ('S', true) => 1,
                        _ => return Err(bad()),
                    };
                    total = total.checked_add(v.checked_mul(unit).ok_or_else(bad)?).ok_or_else(bad)?;
                    any = true;
                }
                _ => return Err(bad()),
            }
        }
        if num.is_some() {
            return Err(bad());
        }
    } else {
        for c in up.chars() {
            match c {
                '0'..='9' => {
                    let v = num.unwrap_or(0).checked_mul(10).and_then(|x| x.checked_add(c as i64 - '0' as i64)).ok_or_else(bad)?;
                    if v > 1_000_000_000 {
                        return Err(bad());
                    }
                    num = Some(v);
                }
                'W' | 'D' | 'H' | 'M' | 'S' => {
                    let v = num.take().ok_or_else(bad)?;
                    let unit = match c {
                        'W' => 604_800,
                        'D' => 86_400,
                        'H' => 3_600,
                        'M' => 60,
                        _ => 1,
                    };
                    total = total.checked_add(v.checked_mul(unit).ok_or_else(bad)?).ok_or_else(bad)?;
                    any = true;
                }
                _ => return Err(bad()),
            }
        }
        if num.is_some() {
            return Err(bad());
        }
    }
    if !any || total < 1 || total > MAX_AGE_SECONDS {
        return Err(bad());
    }
    Ok(total)
}

/// "2d 3h 4m 5s" style text for a non-negative number of seconds.
pub fn human(secs: i64) -> String {
    let s = secs.abs();
    let (d, h, m, sec) = (s / 86_400, (s % 86_400) / 3_600, (s % 3_600) / 60, s % 60);
    let mut parts = Vec::new();
    if d > 0 {
        parts.push(format!("{d}d"));
    }
    if h > 0 {
        parts.push(format!("{h}h"));
    }
    if m > 0 {
        parts.push(format!("{m}m"));
    }
    if sec > 0 || parts.is_empty() {
        parts.push(format!("{sec}s"));
    }
    parts.join(" ")
}

/// Is `timestamp` older than `max_age`, measured against the host clock?
/// Stale means strictly older than max_age.
pub fn staleness(timestamp: &str, max_age: &str, clock: Timestamp) -> Result<Value, ToolError> {
    let ts = parse_instant("timestamp", timestamp)?;
    let max_s = parse_duration(max_age)?;
    let age_ms = clock.as_millisecond() - ts.as_millisecond();
    let max_ms = max_s * 1000;
    let is_future = age_ms < 0;
    let is_stale = age_ms > max_ms;
    let age_s = age_ms.div_euclid(1000);
    let explain = if is_future {
        format!(
            "The timestamp is {} ahead of the host clock, so it is not stale. A timestamp in the future usually means clock skew or a wrong timezone on the producer.",
            human(age_s.abs())
        )
    } else if is_stale {
        format!(
            "Age is {}, which is {} over the limit of {}, so the data is stale. Stale means strictly older than max_age.",
            human(age_s),
            human((age_ms - max_ms) / 1000),
            human(max_s)
        )
    } else {
        format!(
            "Age is {}, within the limit of {} with {} to spare, so the data is fresh. Stale means strictly older than max_age.",
            human(age_s),
            human(max_s),
            human((max_ms - age_ms) / 1000)
        )
    };
    let mut out = json!({
        "timestamp": fmt_utc(ts),
        "age_seconds": age_ms as f64 / 1000.0,
        "age_text": if is_future { format!("-{}", human(age_s.abs())) } else { human(age_s) },
        "max_age_seconds": max_s,
        "max_age_text": human(max_s),
        "is_stale": is_stale,
        "is_future": is_future,
        "margin_seconds": (max_ms - age_ms) as f64 / 1000.0,
        "measured_in": "wall_time",
        "status": "confirmed",
        "explain": format!("{explain} Measured against the host's synced clock, not an atomic or sub-second reference."),
    });
    crate::merge(&mut out, meta(clock));
    Ok(out)
}

/// In market time the timestamp must be within this many wall-clock days of the host
/// clock, so the session walk stays short (about 400 calendar days at most).
pub const MARKET_MAX_SPAN_DAYS: i64 = 400;

/// Like [`staleness`], but age counts only open-market time on `exchange`: regular
/// sessions from the exchange calendar, so weekends, holidays and the hours outside a
/// session add nothing, and early closes and late opens shorten the day. `max_age` is
/// compared to that market age. A timestamp in the future gets a negative market age.
pub fn staleness_market(timestamp: &str, max_age: &str, exchange: &str, clock: Timestamp) -> Result<Value, ToolError> {
    let ts = parse_instant("timestamp", timestamp)?;
    let max_s = parse_duration(max_age)?;
    let ex = markets::load(exchange)?;
    let wall_ms = clock.as_millisecond() - ts.as_millisecond();
    if wall_ms.abs() > MARKET_MAX_SPAN_DAYS * 86_400_000 {
        return Err(ToolError::new(
            "invalid_timestamp",
            format!("With an exchange, timestamp must be within {MARKET_MAX_SPAN_DAYS} days of the host clock (wall time)."),
        ));
    }
    let (lo, hi) = if wall_ms >= 0 { (ts, clock) } else { (clock, ts) };
    let (open_ms, latest) = ex.open_millis(lo, hi)?;
    let market_ms = if wall_ms >= 0 { open_ms } else { -open_ms };
    let max_ms = max_s * 1000;
    let is_future = wall_ms < 0;
    let is_stale = market_ms > max_ms;
    let (wall_s, market_s) = (wall_ms.div_euclid(1000), market_ms.div_euclid(1000));
    let text = |ms: i64, s: i64| if ms < 0 { format!("-{}", human(s.abs())) } else { human(s) };
    let (wall_text, market_text) = (text(wall_ms, wall_s), text(market_ms, market_s));
    let verdict = if is_future {
        format!(
            "The timestamp is {} ahead of the host clock ({} of open {} session time between them), so it is not stale. A timestamp in the future usually means clock skew or a wrong timezone on the producer.",
            human(wall_s.abs()),
            human(market_s.abs()),
            ex.code
        )
    } else if is_stale {
        format!(
            "Market age is {market_text} of open {} session time (wall age {wall_text}), which is {} over the limit of {}, so the data is stale.",
            ex.code,
            human((market_ms - max_ms) / 1000),
            human(max_s)
        )
    } else {
        format!(
            "Market age is {market_text} of open {} session time (wall age {wall_text}), within the limit of {} with {} to spare, so the data is fresh.",
            ex.code,
            human(max_s),
            human((max_ms - market_ms) / 1000)
        )
    };
    let (status, status_note) = calendars::status_for(latest, clock);
    let mut out = json!({
        "timestamp": fmt_utc(ts),
        "exchange": ex.exchange_json(exchange),
        "measured_in": "market_time",
        "wall_age_seconds": wall_ms as f64 / 1000.0,
        "wall_age_text": wall_text,
        "market_age_seconds": market_ms as f64 / 1000.0,
        "market_age_text": market_text,
        "max_age_seconds": max_s,
        "max_age_text": human(max_s),
        "is_stale": is_stale,
        "is_future": is_future,
        "margin_seconds": (max_ms - market_ms) as f64 / 1000.0,
        "status": status,
        "explain": format!(
            "{verdict} Market age counts only regular-session time on {}: weekends, holidays and hours outside a session add nothing, and early closes and late opens shorten the day; pre-market and after-hours are not modeled. Stale means strictly older than max_age.{} {status_note} Measured against the host's synced clock, not an atomic or sub-second reference.",
            ex.code,
            markets::scope_suffix(&ex)
        ),
    });
    if let Some(n) = &ex.cal.scope_note {
        out["exchange_scope"] = json!(n);
    }
    crate::merge(&mut out, meta_with(clock, Some(&ex.cal)));
    Ok(out)
}
