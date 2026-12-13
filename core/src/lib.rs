//! Time engine: current time and timezone conversion from the IANA database.
//!
//! Pure functions. The caller supplies the current instant, so the engine
//! never reads a clock itself and works the same natively and in WASM.
//! Zone rules come from IANA tzdata compiled by `tools/build_tzdata.py`.

pub mod calendars;
pub mod markets;
pub mod mcp;
pub mod staleness;
pub mod tzdb;

use jiff::civil::DateTime;
use jiff::tz::{AmbiguousOffset, Offset, TimeZone};
use jiff::Timestamp;
use serde_json::{json, Value};
use tzdb::Zone;

/// Where the clock comes from. The hosted Worker reads the Cloudflare host clock; the
/// local binary calls [`set_clock_source`] once at start-up, because it reads the
/// machine's own clock and must not claim otherwise.
pub const CLOCK_SOURCE: &str = "cloudflare-host";

static CLOCK_SOURCE_OVERRIDE: std::sync::OnceLock<&'static str> = std::sync::OnceLock::new();

/// Name the clock behind every `retrieved_at`. Call once, before serving requests.
pub fn set_clock_source(name: &'static str) {
    let _ = CLOCK_SOURCE_OVERRIDE.set(name);
}

fn clock_source() -> &'static str {
    CLOCK_SOURCE_OVERRIDE.get().copied().unwrap_or(CLOCK_SOURCE)
}

/// Years the engine answers for. Outside this window it refuses instead of guessing.
pub const MIN_YEAR: i16 = 1970;
pub const MAX_YEAR: i16 = 2100;

const MAX_INPUT_LEN: usize = 64;

pub fn tzdata_version() -> &'static str {
    tzdb::version()
}

#[derive(Debug, Clone, PartialEq)]
pub struct ToolError {
    pub code: &'static str,
    pub message: String,
    /// One or two plain sentences for a human or model reader.
    pub summary: Option<String>,
    pub details: Value,
}

impl ToolError {
    pub(crate) fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self { code, message: message.into(), summary: None, details: Value::Null }
    }
    pub(crate) fn with(mut self, details: Value) -> Self {
        self.details = details;
        self
    }
    pub(crate) fn summarized(mut self, summary: String) -> Self {
        self.summary = Some(summary);
        self
    }
}

/// Fields attached to every response, success or error.
pub fn meta(at: Timestamp) -> Value {
    meta_with(at, None)
}

/// Like `meta`, plus the coverage of the specific calendar a tool used.
pub(crate) fn meta_with(at: Timestamp, cal: Option<&calendars::DayCalendar>) -> Value {
    let (from, to) = calendars::window();
    let mut v = json!({
        "retrieved_at": fmt_utc(at),
        "tzdata_version": tzdata_version(),
        "calendar_data_version": calendars::data_version(),
        "clock_source": clock_source(),
        "coverage": {
            "timezones": format!("{MIN_YEAR}-{MAX_YEAR}"),
            "calendars": format!("{}-{}", from.year(), to.year()),
        },
    });
    if let Some(c) = cal {
        v["calendar_coverage"] = json!(c.coverage_text());
    }
    v
}

/// Echo user text only if it is short and made of plain identifier characters.
pub fn safe_echo(s: &str) -> String {
    let ok = !s.is_empty()
        && s.len() <= MAX_INPUT_LEN
        && s.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '/' | '+' | '-' | ':' | '.' | ' '));
    if ok { s.to_string() } else { "<invalid>".to_string() }
}

pub(crate) fn year_of(ts: Timestamp) -> i16 {
    ts.to_zoned_datetime(TimeZone::UTC).year()
}

pub(crate) fn fmt_civil(d: DateTime) -> String {
    let ms = d.subsec_nanosecond() / 1_000_000;
    format!(
        "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}.{:03}",
        d.year(), d.month(), d.day(), d.hour(), d.minute(), d.second(), ms
    )
}

pub(crate) fn fmt_utc(ts: Timestamp) -> String {
    format!("{}Z", fmt_civil(ts.to_zoned_datetime(TimeZone::UTC).datetime()))
}

/// `+HH:MM`, or `+HH:MM:SS` for the few historical offsets with seconds
/// (for example Africa/Monrovia before 1972), so local times stay exact.
pub(crate) fn fmt_offset(secs: i32) -> String {
    let sign = if secs < 0 { '-' } else { '+' };
    let a = secs.abs();
    if a % 60 == 0 {
        format!("{sign}{:02}:{:02}", a / 3600, (a % 3600) / 60)
    } else {
        format!("{sign}{:02}:{:02}:{:02}", a / 3600, (a % 3600) / 60, a % 60)
    }
}

pub(crate) fn parse_tz(field: &str, s: &str) -> Result<Zone, ToolError> {
    if s.is_empty() || s.len() > MAX_INPUT_LEN {
        return Err(ToolError::new("invalid_timezone", format!("{field} must be an IANA timezone name such as America/New_York.")));
    }
    tzdb::lookup(s).ok_or_else(|| {
        ToolError::new(
            "invalid_timezone",
            format!("{field} '{}' is not a known IANA timezone name. Use names like America/New_York or UTC.", safe_echo(s)),
        )
    })
}

/// Wall time from the parsed input (never the raw user text), for sentences.
fn wall_label(wall: DateTime) -> String {
    let w = fmt_civil(wall);
    let w = w.strip_suffix(".000").unwrap_or(&w);
    format!("{} {}", w.get(11..).unwrap_or(w), w.get(..10).unwrap_or(""))
}

/// RFC 3339 local time of `ts` in `zone`, for example 2026-03-08T01:30:00-05:00.
pub(crate) fn local_time_string(zone: &Zone, ts: Timestamp) -> String {
    let secs = zone.tz.to_offset_info(ts).offset().seconds();
    let wall = fmt_civil(zone.tz.to_datetime(ts));
    let wall = wall.strip_suffix(".000").unwrap_or(&wall);
    format!("{wall}{}", fmt_offset(secs))
}

fn local_view(zone: &Zone, ts: Timestamp) -> Value {
    let info = zone.tz.to_offset_info(ts);
    let local = zone.tz.to_datetime(ts);
    let secs = info.offset().seconds();
    let off = fmt_offset(secs);
    // Local wall time as RFC 3339: trim the fixed ".000" when there is no fraction.
    let wall = fmt_civil(local);
    let wall = wall.strip_suffix(".000").unwrap_or(&wall);
    json!({
        "timezone": zone.name,
        "local_time": format!("{wall}{off}"),
        "utc_offset": off,
        "utc_offset_seconds": secs,
        "abbreviation": info.abbreviation(),
        "is_dst": info.dst().is_dst(),
    })
}

/// A candidate instant for an ambiguous or nonexistent wall time. `read_with_offset`
/// and `read_with_abbreviation` are the ones used to read the wall time into this
/// instant, taken from the zone's rules at `read_with`. For an overlap that is the
/// instant itself. For a gap it is the instant on the other side of the jump.
fn candidate(zone: &Zone, instant: Timestamp, read_with: Timestamp) -> Value {
    let info = zone.tz.to_offset_info(read_with);
    json!({
        "instant": fmt_utc(instant),
        "read_with_offset": fmt_offset(info.offset().seconds()),
        "read_with_abbreviation": info.abbreviation(),
    })
}

/// "06:30Z on 2026-03-08 (read with EDT, -04:00)" style label for the summary sentence.
fn label(c: &Value) -> String {
    let t = c["instant"].as_str().unwrap_or("");
    let hhmm = t.get(11..16).unwrap_or(t);
    format!(
        "{}Z on {} (read with {}, {})",
        hhmm,
        t.get(..10).unwrap_or(""),
        c["read_with_abbreviation"].as_str().unwrap_or(""),
        c["read_with_offset"].as_str().unwrap_or("")
    )
}

pub(crate) fn check_year(year: i16) -> Result<(), ToolError> {
    if (MIN_YEAR..=MAX_YEAR).contains(&year) {
        Ok(())
    } else {
        Err(ToolError::new(
            "out_of_coverage",
            format!("Year is outside the supported window {MIN_YEAR}-{MAX_YEAR}. No answer is given outside it."),
        ))
    }
}

/// Current time in `tz`, from the supplied host-clock instant.
pub fn now(tz: &str, at: Timestamp) -> Result<Value, ToolError> {
    let zone = parse_tz("timezone", tz)?;
    check_year(year_of(at))?;
    let view = local_view(&zone, at);
    let mut out = json!({
        "utc": fmt_utc(at),
        "unix_ms": at.as_millisecond(),
        "status": "confirmed",
        "explain": format!(
            "Host clock instant shown in {} using offset {} from IANA tzdata {}. The clock is the host's synced clock, not an atomic or sub-second reference.",
            zone.name, view["utc_offset"].as_str().unwrap_or(""), tzdata_version()
        ),
    });
    merge(&mut out, view);
    merge(&mut out, meta(at));
    Ok(out)
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Disambiguation {
    Reject,
    Earlier,
    Later,
}

impl Disambiguation {
    pub fn parse(s: &str) -> Result<Self, ToolError> {
        match s {
            "reject" => Ok(Self::Reject),
            "earlier" => Ok(Self::Earlier),
            "later" => Ok(Self::Later),
            _ => Err(ToolError::new("invalid_argument", "disambiguation must be one of: reject, earlier, later.")),
        }
    }
}

enum Resolution {
    Unique(Timestamp),
    /// Wall time occurs twice (clocks go back). Instants sorted: (first, second).
    Ambiguous(Timestamp, Timestamp),
    /// Wall time never occurs (clocks go forward). Candidates sorted: (earlier, later).
    Gap(Timestamp, Timestamp),
}

fn at_offset(o: Offset, wall: DateTime) -> Result<Timestamp, ToolError> {
    o.to_timestamp(wall)
        .map_err(|_| ToolError::new("out_of_coverage", "Time is outside the supported range."))
}

/// Find every instant at which `tz` shows the wall time `wall`.
fn resolve(tz: &TimeZone, wall: DateTime) -> Result<Resolution, ToolError> {
    Ok(match tz.to_ambiguous_timestamp(wall).offset() {
        AmbiguousOffset::Unambiguous { offset } => Resolution::Unique(at_offset(offset, wall)?),
        // Fold: `before` is the offset in force before the clocks go back.
        AmbiguousOffset::Fold { before, after } => {
            Resolution::Ambiguous(at_offset(before, wall)?, at_offset(after, wall)?)
        }
        // Gap: reading the wall time with the post-jump offset gives the earlier instant.
        AmbiguousOffset::Gap { before, after } => {
            Resolution::Gap(at_offset(after, wall)?, at_offset(before, wall)?)
        }
    })
}

enum Parsed {
    Local(DateTime),
    Instant(Timestamp, i32),
}

fn parse_time(s: &str) -> Result<Parsed, ToolError> {
    let bad = || {
        ToolError::new(
            "invalid_time",
            "time must be ISO 8601 date and time, for example 2026-03-08T02:30:00 (wall time in from_tz) or 2026-03-08T07:30:00Z (with an offset).",
        )
    };
    if s.len() < 16 || s.len() > MAX_INPUT_LEN || !s.is_ascii() {
        return Err(bad());
    }
    let mut s = s.to_string();
    if s.as_bytes()[10] == b' ' {
        s.replace_range(10..11, "T");
    }
    if s.as_bytes()[10] != b'T' {
        return Err(bad());
    }
    let b = s.as_bytes();
    let n = b.len();

    // Optional trailing offset: Z or +HH:MM / -HH:MM.
    let (head, offset) = if b[n - 1] == b'Z' || b[n - 1] == b'z' {
        (&s[..n - 1], Some(0))
    } else if n >= 6 && (b[n - 6] == b'+' || b[n - 6] == b'-') && b[n - 3] == b':' {
        let digits = |r: &[u8]| r.iter().all(u8::is_ascii_digit);
        if !digits(&b[n - 5..n - 3]) || !digits(&b[n - 2..]) {
            return Err(bad());
        }
        let h: i32 = s[n - 5..n - 3].parse().map_err(|_| bad())?;
        let m: i32 = s[n - 2..].parse().map_err(|_| bad())?;
        if h > 23 || m > 59 {
            return Err(bad());
        }
        let sign = if b[n - 6] == b'-' { -1 } else { 1 };
        (&s[..n - 6], Some(sign * (h * 3600 + m * 60)))
    } else {
        (&s[..], None)
    };
    if head.contains(|c: char| !(c.is_ascii_digit() || matches!(c, '-' | ':' | 'T' | '.'))) {
        return Err(bad());
    }
    let wall: DateTime = head.parse().map_err(|_| bad())?;
    match offset {
        None => Ok(Parsed::Local(wall)),
        Some(secs) => {
            let off = Offset::from_seconds(secs).map_err(|_| bad())?;
            Ok(Parsed::Instant(at_offset(off, wall)?, secs))
        }
    }
}

/// Convert a time from `from_tz` to `to_tz`.
///
/// A wall time that falls in a DST gap or overlap is rejected with both
/// candidate instants, unless `disambiguation` is `earlier` or `later`
/// (ordered by instant).
pub fn convert(
    time: &str,
    from_tz: &str,
    to_tz: &str,
    disambiguation: Disambiguation,
    at: Timestamp,
) -> Result<Value, ToolError> {
    let from = parse_tz("from_tz", from_tz)?;
    let to = parse_tz("to_tz", to_tz)?;
    let off_at = |ts: Timestamp| from.tz.to_offset_info(ts).offset().seconds();

    let (instant, resolution_note, explain_input) = match parse_time(time)? {
        Parsed::Instant(inst, given_offset) => {
            check_year(year_of(inst))?;
            let actual = off_at(inst);
            if actual != given_offset {
                return Err(ToolError::new(
                    "offset_mismatch",
                    format!(
                        "The time carries offset {} but {} has offset {} at that instant. Pass a wall time without an offset, or fix from_tz.",
                        fmt_offset(given_offset), from.name, fmt_offset(actual)
                    ),
                )
                .with(json!({ "given_offset": fmt_offset(given_offset), "timezone_offset": fmt_offset(actual) })));
            }
            (
                inst,
                "exact",
                format!("Input carried offset {} which matches {} at that instant.", fmt_offset(given_offset), from.name),
            )
        }
        Parsed::Local(wall) => {
            check_year(wall.year())?;
            match resolve(&from.tz, wall)? {
                Resolution::Unique(i) => (i, "unique", format!("Wall time occurs exactly once in {}.", from.name)),
                Resolution::Ambiguous(first, second) => {
                    let fo = fmt_offset(off_at(first));
                    let so = fmt_offset(off_at(second));
                    let msg = format!(
                        "This wall time happens twice in {} (clocks go back): at offset {fo} and again at {so}.",
                        from.name
                    );
                    match disambiguation {
                        Disambiguation::Reject => {
                            let (e, l) = (candidate(&from, first, first), candidate(&from, second, second));
                            let summary = format!(
                                "{} happens twice in {} because clocks go back. The earlier instant is {}; the later is {}. Set disambiguation to earlier or later.",
                                wall_label(wall), from.name, label(&e), label(&l)
                            );
                            return Err(ToolError::new(
                                "ambiguous_local_time",
                                format!("{msg} Set disambiguation to earlier or later."),
                            )
                            .summarized(summary)
                            .with(json!({ "earlier": e, "later": l })))
                        }
                        Disambiguation::Earlier => (first, "ambiguous_earlier", format!("{msg} Chose the earlier instant (offset {fo}).")),
                        Disambiguation::Later => (second, "ambiguous_later", format!("{msg} Chose the later instant (offset {so}).")),
                    }
                }
                Resolution::Gap(first, second) => {
                    let fo = fmt_offset(off_at(first));
                    let so = fmt_offset(off_at(second));
                    let msg = format!(
                        "This wall time does not exist in {} (clocks go forward). It is skipped by the DST transition.",
                        from.name
                    );
                    match disambiguation {
                        Disambiguation::Reject => {
                            // The earlier instant reads the wall time with the post-jump offset
                            // (the zone's state at `second`), the later one with the pre-jump offset.
                            let (e, l) = (candidate(&from, first, second), candidate(&from, second, first));
                            let summary = format!(
                                "{} does not exist in {} because clocks jump forward. Read with the new offset it is {}; read with the old offset it is {}. Set disambiguation to earlier or later, or pick another time.",
                                wall_label(wall), from.name, label(&e), label(&l)
                            );
                            return Err(ToolError::new(
                                "nonexistent_local_time",
                                format!("{msg} Set disambiguation to earlier or later, or pick a different time."),
                            )
                            .summarized(summary)
                            .with(json!({ "earlier": e, "later": l })))
                        }
                        // The earlier instant reads the wall time with the offset in force after the jump,
                        // which is the offset at the later instant.
                        Disambiguation::Earlier => (
                            first,
                            "gap_earlier",
                            format!("{msg} Chose the earlier instant, reading the wall time with the offset {so} that is in force after the jump."),
                        ),
                        Disambiguation::Later => (
                            second,
                            "gap_later",
                            format!("{msg} Chose the later instant, reading the wall time with the offset {fo} that is in force before the jump."),
                        ),
                    }
                }
            }
        }
    };

    check_year(year_of(instant))?;
    let future = instant > at;
    let status = if future { "projected" } else { "confirmed" };
    let rule_note = if future {
        "Future instant: computed from current tzdata rules; a government can still change them."
    } else {
        "Past instant: computed from the historical rules in tzdata."
    };
    let mut out = json!({
        "utc": fmt_utc(instant),
        "from": local_view(&from, instant),
        "to": local_view(&to, instant),
        "resolution": resolution_note,
        "status": status,
        "explain": format!("{explain_input} {rule_note} tzdata {}.", tzdata_version()),
    });
    merge(&mut out, meta(at));
    Ok(out)
}

pub(crate) fn merge(dst: &mut Value, src: Value) {
    if let (Some(d), Value::Object(s)) = (dst.as_object_mut(), src) {
        d.extend(s);
    }
}
