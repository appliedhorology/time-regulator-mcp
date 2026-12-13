//! Business-day calendars loaded from the exported JSON (tools/export_calendars.py).
//!
//! The data holds holiday dates per country and closed days per exchange. All
//! business-day math (weekends plus holiday data) happens here.

use crate::{meta_with, safe_echo, ToolError};
use jiff::civil::{Date, Weekday};
use jiff::Timestamp;
use serde_json::{json, Value};
use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;
use std::sync::OnceLock;

include!(concat!(env!("OUT_DIR"), "/calendar_index.rs"));

static META_JSON: &str = include_str!("../data/calendars/META.json");

pub const MAX_STEPS: i64 = 3650;
const MAX_SKIPPED_LISTED: usize = 20;

struct Meta {
    calendar_data_version: String,
    generated: String,
}

fn data_meta() -> &'static Meta {
    static M: OnceLock<Meta> = OnceLock::new();
    M.get_or_init(|| {
        let v: Value = serde_json::from_str(META_JSON).expect("calendar META.json");
        Meta { calendar_data_version: string_of(&v, "calendar_data_version"), generated: string_of(&v, "generated") }
    })
}

pub fn data_version() -> &'static str {
    &data_meta().calendar_data_version
}

/// Date the calendar data was generated; later dates cannot be "confirmed".
pub fn data_generated() -> Date {
    data_meta().generated.parse().expect("generated date")
}

/// First and last supported date of the whole calendar window.
pub fn window() -> (Date, Date) {
    (Date::constant(1990, 1, 1), Date::constant(2040, 12, 31))
}

// ---- file formats ----
//
// Read from `Value` by hand rather than with serde derives: the derived
// deserializers are a lot of code for the runtime to compile on a cold start.

fn string_of(v: &Value, key: &str) -> String {
    v[key].as_str().unwrap_or_else(|| panic!("calendar json: {key}")).to_string()
}

fn int_of(v: &Value, key: &str) -> i64 {
    v[key].as_i64().unwrap_or_else(|| panic!("calendar json: {key}"))
}

fn ints_of(v: &Value, key: &str) -> Vec<i8> {
    v[key].as_array().unwrap_or_else(|| panic!("calendar json: {key}")).iter().map(|x| x.as_i64().expect("int") as i8).collect()
}

fn strings_of(v: &Value, key: &str) -> Vec<String> {
    v[key].as_array().unwrap_or_else(|| panic!("calendar json: {key}")).iter().map(|x| x.as_str().expect("string").to_string()).collect()
}

fn opt_string(v: &Value) -> Option<String> {
    v.as_str().map(str::to_string)
}

/// `[ymd, name index]` pairs.
fn closed_of(v: &Value, key: &str) -> Vec<(i32, usize)> {
    v[key]
        .as_array()
        .unwrap_or_else(|| panic!("calendar json: {key}"))
        .iter()
        .map(|e| (e[0].as_i64().expect("date") as i32, e[1].as_u64().expect("name index") as usize))
        .collect()
}

/// `[ymd or null, "HH:MM"]` pairs.
fn times_of(v: &Value, key: &str) -> Vec<(Option<i32>, String)> {
    v[key]
        .as_array()
        .unwrap_or_else(|| panic!("calendar json: {key}"))
        .iter()
        .map(|e| (e[0].as_i64().map(|d| d as i32), e[1].as_str().expect("time").to_string()))
        .collect()
}

pub(crate) struct HolidayFile {
    code: String,
    name: String,
    from_year: i16,
    to_year: i16,
    weekend: Vec<i8>,
    names: Vec<String>,
    holidays: Vec<(i32, usize)>,
    scope_note: Option<String>,
}

impl HolidayFile {
    fn parse(json: &str) -> Self {
        let v: Value = serde_json::from_str(json).expect("holiday json");
        Self {
            code: string_of(&v, "code"),
            name: string_of(&v, "name"),
            from_year: int_of(&v, "from_year") as i16,
            to_year: int_of(&v, "to_year") as i16,
            weekend: ints_of(&v, "weekend"),
            names: strings_of(&v, "names"),
            holidays: closed_of(&v, "holidays"),
            scope_note: opt_string(&v["scope_note"]),
        }
    }
}

pub(crate) struct ExchangeFile {
    pub scope_note: Option<String>,
    pub code: String,
    pub name: String,
    pub tz: String,
    pub from: i32,
    pub to: i32,
    pub weekend: Vec<i8>,
    pub open_times: Vec<(Option<i32>, String)>,
    pub close_times: Vec<(Option<i32>, String)>,
    pub names: Vec<String>,
    pub closed: Vec<(i32, usize)>,
    pub exceptions: Vec<(i32, Option<String>, Option<String>, usize)>,
}

impl ExchangeFile {
    fn parse(json: &str) -> Self {
        let v: Value = serde_json::from_str(json).expect("exchange json");
        Self {
            scope_note: opt_string(&v["scope_note"]),
            code: string_of(&v, "code"),
            name: string_of(&v, "name"),
            tz: string_of(&v, "tz"),
            from: int_of(&v, "from") as i32,
            to: int_of(&v, "to") as i32,
            weekend: ints_of(&v, "weekend"),
            open_times: times_of(&v, "open_times"),
            close_times: times_of(&v, "close_times"),
            names: strings_of(&v, "names"),
            closed: closed_of(&v, "closed"),
            exceptions: v["exceptions"]
                .as_array()
                .expect("calendar json: exceptions")
                .iter()
                .map(|e| (e[0].as_i64().expect("date") as i32, opt_string(&e[1]), opt_string(&e[2]), e[3].as_u64().expect("name index") as usize))
                .collect(),
        }
    }
}

pub(crate) fn ymd(d: Date) -> i32 {
    d.year() as i32 * 10000 + d.month() as i32 * 100 + d.day() as i32
}

pub(crate) fn from_ymd(v: i32) -> Date {
    Date::constant((v / 10000) as i16, ((v / 100) % 100) as i8, (v % 100) as i8)
}

// ---- a calendar of closed days ----

/// What a date is on a given calendar.
#[derive(Debug, Clone, PartialEq)]
pub enum Day<'a> {
    Open,
    Weekend,
    Closed(&'a str),
}

pub struct DayCalendar {
    pub code: String,
    pub name: String,
    pub kind: &'static str,
    /// Limits of what the calendar covers, e.g. which UK nations are not modeled.
    pub scope_note: Option<String>,
    pub first: Date,
    pub last: Date,
    weekend: [bool; 7],
    names: Vec<String>,
    /// Sorted by date.
    closed: Vec<(i32, usize)>,
}

impl DayCalendar {
    fn weekend_mask(days: &[i8]) -> [bool; 7] {
        let mut m = [false; 7];
        for &d in days {
            m[d as usize] = true;
        }
        m
    }

    pub(crate) fn from_holidays(f: HolidayFile) -> Self {
        Self {
            code: f.code,
            name: f.name,
            kind: "country",
            scope_note: f.scope_note,
            first: Date::constant(f.from_year, 1, 1),
            last: Date::constant(f.to_year, 12, 31),
            weekend: Self::weekend_mask(&f.weekend),
            names: f.names,
            closed: f.holidays,
        }
    }

    pub(crate) fn from_exchange(f: &ExchangeFile) -> Self {
        Self {
            code: f.code.clone(),
            name: f.name.clone(),
            kind: "exchange",
            scope_note: f.scope_note.clone(),
            first: from_ymd(f.from),
            last: from_ymd(f.to),
            weekend: Self::weekend_mask(&f.weekend),
            names: f.names.clone(),
            closed: f.closed.clone(),
        }
    }

    pub fn is_weekend(&self, d: Date) -> bool {
        self.weekend[d.weekday().to_monday_zero_offset() as usize]
    }

    /// Weekend takes precedence over a holiday that falls on a weekend.
    pub fn day(&self, d: Date) -> Day<'_> {
        if self.is_weekend(d) {
            return Day::Weekend;
        }
        match self.closed.binary_search_by_key(&ymd(d), |c| c.0) {
            Ok(i) => Day::Closed(&self.names[self.closed[i].1]),
            Err(_) => Day::Open,
        }
    }

    pub fn covers(&self, d: Date) -> bool {
        d >= self.first && d <= self.last
    }

    pub fn coverage_text(&self) -> String {
        format!("{} to {}", self.first, self.last)
    }
}

// ---- lookup ----

/// Codes accepted by the business-day tools, for error messages.
pub fn supported_codes() -> String {
    let v: Vec<&str> = HOLIDAY_FILES.iter().map(|f| f.0).collect();
    let mut out = v.join(", ");
    out.push_str(", ");
    out.push_str(&exchange_codes());
    out
}

/// Exchange codes and aliases, e.g. "XNYS (NYSE), XPAR (PARIS)".
pub fn exchange_codes() -> String {
    EXCHANGE_CODES.to_string()
}

fn clean_code(raw: &str, field: &str) -> Result<String, ToolError> {
    if raw.is_empty() || raw.len() > 16 || !raw.chars().all(|c| c.is_ascii_alphanumeric()) {
        return Err(ToolError::new(
            "invalid_calendar",
            format!("{field} must be a short code such as US, DE or NYSE. Supported: {}.", supported_codes()),
        ));
    }
    Ok(raw.to_ascii_uppercase())
}

/// Find the exchange file for a public code (NYSE, XNYS, ...).
pub(crate) fn exchange_file(raw: &str, field: &str) -> Result<Option<ExchangeFile>, ToolError> {
    let code = clean_code(raw, field)?;
    // Match on the generated alias table, then parse only the one file.
    for (mic, aliases, json) in EXCHANGE_FILES {
        if *mic == code || aliases.iter().any(|a| a.eq_ignore_ascii_case(&code)) {
            return Ok(Some(ExchangeFile::parse(json)));
        }
    }
    Ok(None)
}

/// The code as the caller gave it, upper-cased. Only validated short alphanumerics reach responses.
pub(crate) fn requested_code(raw: &str) -> String {
    raw.to_ascii_uppercase()
}

thread_local! {
    // Parsed calendars live for the life of the isolate (Workers are single threaded).
    static CACHE: RefCell<HashMap<String, Rc<DayCalendar>>> = RefCell::new(HashMap::new());
}

pub fn load(raw: &str, field: &str) -> Result<Rc<DayCalendar>, ToolError> {
    let mut code = clean_code(raw, field)?;
    if code == "EL" {
        code = "GR".into(); // EU code for Greece
    } else if code == "UK" {
        code = "GB".into(); // common alias for the ISO code
    }
    if let Some(hit) = CACHE.with(|c| c.borrow().get(&code).cloned()) {
        return Ok(hit);
    }
    let cal = if let Some((_, json)) = HOLIDAY_FILES.iter().find(|f| f.0 == code) {
        let f = HolidayFile::parse(json);
        DayCalendar::from_holidays(f)
    } else if let Some(f) = exchange_file(raw, field)? {
        DayCalendar::from_exchange(&f)
    } else {
        return Err(ToolError::new(
            "invalid_calendar",
            format!("{field} '{}' is not supported. Supported: {}.", safe_echo(raw), supported_codes()),
        ));
    };
    let cal = Rc::new(cal);
    CACHE.with(|c| c.borrow_mut().insert(code.clone(), cal.clone()));
    // Exchanges are cached under their MIC too, so aliases resolve to the same entry next time.
    CACHE.with(|c| c.borrow_mut().insert(cal.code.clone(), cal.clone()));
    Ok(cal)
}

// ---- dates ----

pub(crate) fn parse_date(field: &str, s: &str) -> Result<Date, ToolError> {
    let bad = || ToolError::new("invalid_date", format!("{field} must be a calendar date like 2026-03-08 (YYYY-MM-DD)."));
    let b = s.as_bytes();
    if b.len() != 10 || b[4] != b'-' || b[7] != b'-' || !s.is_ascii() {
        return Err(bad());
    }
    s.parse::<Date>().map_err(|_| bad())
}

fn weekday_name(w: Weekday) -> &'static str {
    match w {
        Weekday::Monday => "Monday",
        Weekday::Tuesday => "Tuesday",
        Weekday::Wednesday => "Wednesday",
        Weekday::Thursday => "Thursday",
        Weekday::Friday => "Friday",
        Weekday::Saturday => "Saturday",
        Weekday::Sunday => "Sunday",
    }
}

pub(crate) fn weekday_of(d: Date) -> &'static str {
    weekday_name(d.weekday())
}

fn out_of_coverage(cal: &DayCalendar, what: &str) -> ToolError {
    ToolError::new(
        "out_of_coverage",
        format!("{what} is outside the {} calendar coverage ({}). No answer is given outside it.", cal.code, cal.coverage_text()),
    )
}

/// `confirmed` only for dates up to the data generation date and up to the host clock.
/// Everything later is computed from rules and can still change.
pub fn status_for(latest: Date, clock: Timestamp) -> (&'static str, String) {
    let today = clock.to_zoned_datetime(jiff::tz::TimeZone::UTC).date();
    let gen = data_generated();
    if latest <= today && latest <= gen {
        ("confirmed", format!("Dates up to {latest} are covered by calendar data generated on {gen}."))
    } else if latest > today {
        (
            "projected",
            "Includes dates after today, computed from fixed holiday rules; governments and exchanges can still announce changes or ad hoc closures.".to_string(),
        )
    } else {
        (
            "projected",
            format!("Includes dates after the calendar data was generated ({gen}), so later announcements are not reflected."),
        )
    }
}

fn day_label(d: Date) -> String {
    format!("{} {}", &weekday_name(d.weekday())[..3], d)
}

// ---- tools ----

fn scope_suffix(cal: &DayCalendar) -> String {
    cal.scope_note.as_ref().map(|n| format!(" {n}")).unwrap_or_default()
}

pub fn is_business_day(date: &str, calendar: &str, clock: Timestamp) -> Result<Value, ToolError> {
    let cal = load(calendar, "calendar")?;
    let d = parse_date("date", date)?;
    if !cal.covers(d) {
        return Err(out_of_coverage(&cal, "Date"));
    }
    // An exchange calendar answers "does this market trade", a country calendar answers
    // "is this a working day". They differ (Good Friday), so they get different names.
    let trading = cal.kind == "exchange";
    let (reason, holiday, why) = match cal.day(d) {
        Day::Open if trading => ("trading_day", None, format!("{} is a weekday and the {} market is open (not a market holiday).", day_label(d), cal.code)),
        Day::Open => ("business_day", None, format!("{} is a weekday and not a holiday on the {} calendar.", day_label(d), cal.code)),
        Day::Weekend => ("weekend", None, format!("{} falls on a weekend on the {} calendar.", day_label(d), cal.code)),
        Day::Closed(n) if trading => (
            "market_holiday",
            Some(n.to_string()),
            format!("{} is a market holiday on the {} calendar: {n}.", day_label(d), cal.code),
        ),
        Day::Closed(n) => (
            "holiday",
            Some(n.to_string()),
            format!("{} is a holiday on the {} calendar: {n}.", day_label(d), cal.code),
        ),
    };
    let (status, status_note) = status_for(d, clock);
    let mut out = json!({
        "date": d.to_string(),
        "weekday": weekday_of(d),
        "calendar": cal.code,
        "calendar_requested": requested_code(calendar),
        "calendar_name": cal.name,
        "calendar_kind": cal.kind,
        "day_type": if trading { "trading_day" } else { "business_day" },
        "reason": reason,
        "status": status,
        "explain": format!("{why}{} {status_note}", scope_suffix(&cal)),
        "calendar_coverage": cal.coverage_text(),
    });
    // Exchange calendars never carry is_business_day, so an agent cannot read it next to a
    // country's answer for the same date and see a contradiction.
    let open = matches!(reason, "business_day" | "trading_day");
    out[if trading { "is_trading_day" } else { "is_business_day" }] = json!(open);
    if let Some(n) = &cal.scope_note {
        out["calendar_scope"] = json!(n);
    }
    if let Some(h) = holiday {
        out["holiday_name"] = json!(h);
    }
    crate::merge(&mut out, meta_with(clock, Some(&cal)));
    Ok(out)
}

pub fn add_business_days(date: &str, n: i64, calendar: &str, clock: Timestamp) -> Result<Value, ToolError> {
    let cal = load(calendar, "calendar")?;
    let start = parse_date("date", date)?;
    if n.abs() > MAX_STEPS {
        return Err(ToolError::new("invalid_argument", format!("n must be between -{MAX_STEPS} and {MAX_STEPS}.")));
    }
    if !cal.covers(start) {
        return Err(out_of_coverage(&cal, "Start date"));
    }
    let unit = if cal.kind == "exchange" { "trading day" } else { "business day" };
    let mut cur = start;
    let mut left = n.abs();
    let mut weekend_days = 0u32;
    // Names are borrowed from the calendar; only the few reported ones are copied later.
    let mut holidays: Vec<(Date, &str)> = Vec::new();
    while left > 0 {
        cur = (if n >= 0 { cur.tomorrow() } else { cur.yesterday() })
            .map_err(|_| out_of_coverage(&cal, "Result"))?;
        if !cal.covers(cur) {
            return Err(out_of_coverage(&cal, "Result"));
        }
        match cal.day(cur) {
            Day::Open => left -= 1,
            Day::Weekend => weekend_days += 1,
            Day::Closed(name) => holidays.push((cur, name)),
        }
    }
    // Report skipped holidays in calendar order whichever way we counted.
    holidays.sort_by_key(|h| h.0);
    let start_note = match cal.day(start) {
        Day::Open => String::new(),
        Day::Weekend => " The start date is on a weekend; counting starts from the day after it in that direction.".to_string(),
        Day::Closed(h) => format!(" The start date is a holiday ({h}); counting starts from the day after it in that direction."),
    };
    let (status, status_note) = status_for(start.max(cur), clock);

    let dir = if n >= 0 { "forward" } else { "back" };
    let skipped_text = if holidays.is_empty() {
        "no holidays".to_string()
    } else {
        let shown: Vec<String> = holidays
            .iter()
            .take(MAX_SKIPPED_LISTED)
            .map(|(d, nme)| format!("{d} {nme}"))
            .collect();
        let more = holidays.len().saturating_sub(MAX_SKIPPED_LISTED);
        format!(
            "{} holiday{} ({}{})",
            holidays.len(),
            if holidays.len() == 1 { "" } else { "s" },
            shown.join("; "),
            if more > 0 { format!("; and {more} more") } else { String::new() }
        )
    };
    let explain = if n == 0 {
        format!("n is 0, so the date is returned unchanged.{start_note} {status_note}")
    } else {
        format!(
            "Counted {} {unit}{} {dir} from {} on the {} calendar ({}), skipping {weekend_days} weekend day{} and {skipped_text}. {status_note}{start_note}",
            n.abs(),
            if n.abs() == 1 { "" } else { "s" },
            day_label(start),
            cal.code,
            cal.name,
            if weekend_days == 1 { "" } else { "s" },
        )
    };
    let mut out = json!({
        "start_date": start.to_string(),
        "n": n,
        "calendar": cal.code,
        "calendar_requested": requested_code(calendar),
        "calendar_name": cal.name,
        "calendar_kind": cal.kind,
        "day_type": if cal.kind == "exchange" { "trading_day" } else { "business_day" },
        "result_date": cur.to_string(),
        "result_weekday": weekday_of(cur),
        "skipped_weekend_days": weekend_days,
        "skipped_holiday_count": holidays.len(),
        "skipped_holidays": holidays.iter().take(MAX_SKIPPED_LISTED).map(|(d, n)| json!({"date": d.to_string(), "name": n})).collect::<Vec<_>>(),
        "status": status,
        "explain": format!("{explain}{}", scope_suffix(&cal)),
        "calendar_coverage": cal.coverage_text(),
    });
    if let Some(n) = &cal.scope_note {
        out["calendar_scope"] = json!(n);
    }
    crate::merge(&mut out, meta_with(clock, Some(&cal)));
    Ok(out)
}
