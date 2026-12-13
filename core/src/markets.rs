//! Exchange sessions and market status, from the exported exchange calendars.
//!
//! A session runs from its open to its close, with the open instant included
//! and the close instant excluded. Pre-market, after-hours and holidays
//! announced after the data was generated are not modeled.

use crate::calendars::{self, from_ymd, status_for, weekday_of, Day, DayCalendar, ExchangeFile};
use crate::staleness::parse_instant;
use crate::tzdb;
use crate::{fmt_utc, local_time_string, meta_with, ToolError};
use jiff::civil::Date;
use jiff::{Timestamp, ToSpan};
use serde_json::{json, Value};
use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

const MAX_SEARCH_DAYS: i32 = 400;

type Hm = (i8, i8);

fn parse_hm(s: &str) -> Hm {
    let (h, m) = s.split_once(':').expect("HH:MM");
    (h.parse().expect("hour"), m.parse().expect("minute"))
}

pub struct Exchange {
    pub code: String,
    pub name: String,
    pub tz: String,
    pub(crate) cal: DayCalendar,
    zone: crate::tzdb::Zone,
    open_eras: Vec<(Option<Date>, Hm)>,
    close_eras: Vec<(Option<Date>, Hm)>,
    /// (date, open override, close override, name index), sorted by date.
    exceptions: Vec<(i32, Option<Hm>, Option<Hm>, usize)>,
    names: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct Session {
    pub date: Date,
    pub open: Timestamp,
    pub close: Timestamp,
    pub early_close: bool,
    pub late_open: bool,
    pub note: Option<String>,
}

pub fn supported_exchanges() -> String {
    calendars::exchange_codes()
}

thread_local! {
    static CACHE: RefCell<HashMap<String, Rc<Exchange>>> = RefCell::new(HashMap::new());
}

pub fn load(raw: &str) -> Result<Rc<Exchange>, ToolError> {
    let key = raw.to_ascii_uppercase();
    if let Some(hit) = CACHE.with(|c| c.borrow().get(&key).cloned()) {
        return Ok(hit);
    }
    let ex = Rc::new(build(raw)?);
    // Only cache short plain codes; anything else already failed validation.
    CACHE.with(|c| c.borrow_mut().insert(key, ex.clone()));
    Ok(ex)
}

fn build(raw: &str) -> Result<Exchange, ToolError> {
    let f: ExchangeFile = calendars::exchange_file(raw, "exchange")?.ok_or_else(|| {
        ToolError::new(
            "invalid_exchange",
            format!("exchange '{}' is not supported. Supported: {}.", crate::safe_echo(raw), supported_exchanges()),
        )
    })?;
    let zone = tzdb::lookup(&f.tz).expect("exchange timezone in tzdata");
    let eras = |v: &[(Option<i32>, String)]| -> Vec<(Option<Date>, Hm)> {
        v.iter().map(|(d, t)| (d.map(from_ymd), parse_hm(t))).collect()
    };
    Ok(Exchange {
        cal: DayCalendar::from_exchange(&f),
        zone,
        open_eras: eras(&f.open_times),
        close_eras: eras(&f.close_times),
        exceptions: f
            .exceptions
            .iter()
            .map(|(d, o, c, n)| (*d, o.as_deref().map(parse_hm), c.as_deref().map(parse_hm), *n))
            .collect(),
        code: f.code,
        name: f.name,
        tz: f.tz,
        names: f.names,
    })
}

fn era_at(eras: &[(Option<Date>, Hm)], d: Date) -> Hm {
    let mut cur = eras[0].1;
    for (start, t) in eras {
        if start.map_or(true, |s| s <= d) {
            cur = *t;
        }
    }
    cur
}

impl Exchange {
    fn at(&self, d: Date, hm: Hm) -> Timestamp {
        let wall = d.at(hm.0, hm.1, 0, 0);
        self.zone.tz.to_zoned_datetime(wall).expect("session time in range").timestamp()
    }

    /// The session on `d`, if the exchange is open that day.
    pub fn session(&self, d: Date) -> Option<Session> {
        if !matches!(self.cal.day(d), Day::Open) {
            return None;
        }
        let mut open = era_at(&self.open_eras, d);
        let mut close = era_at(&self.close_eras, d);
        let (mut early, mut late, mut note) = (false, false, None);
        if let Ok(i) = self.exceptions.binary_search_by_key(&calendars::ymd(d), |e| e.0) {
            let (_, o, c, n) = &self.exceptions[i];
            if let Some(o) = o {
                open = *o;
                late = true;
            }
            if let Some(c) = c {
                close = *c;
                early = true;
            }
            note = Some(self.names[*n].clone());
        }
        Some(Session { date: d, open: self.at(d, open), close: self.at(d, close), early_close: early, late_open: late, note })
    }

    fn local_date(&self, ts: Timestamp) -> Date {
        self.zone.tz.to_datetime(ts).date()
    }

    /// Milliseconds of regular-session time inside `[lo, hi]`, and the later of the two
    /// local dates (for the confirmed/projected status). Both ends must be inside the
    /// calendar's coverage. Sessions never cross local midnight, so only the dates from
    /// `lo` to `hi` can contribute. The caller bounds the span.
    pub fn open_millis(&self, lo: Timestamp, hi: Timestamp) -> Result<(i64, Date), ToolError> {
        let (first, last) = (self.local_date(lo), self.local_date(hi));
        if !self.cal.covers(first) || !self.cal.covers(last) {
            return Err(self.out_of_coverage());
        }
        let (lo_ms, hi_ms) = (lo.as_millisecond(), hi.as_millisecond());
        let mut total = 0i64;
        let mut d = first;
        while d <= last {
            if let Some(s) = self.session(d) {
                let from = s.open.as_millisecond().max(lo_ms);
                let to = s.close.as_millisecond().min(hi_ms);
                if to > from {
                    total += to - from;
                }
            }
            d = d.checked_add(1.day()).map_err(|_| self.out_of_coverage())?;
        }
        Ok((total, last.max(first)))
    }

    /// First session whose open is strictly after `at`.
    fn next_open_after(&self, at: Timestamp) -> Result<Session, ToolError> {
        let mut d = self.local_date(at);
        for _ in 0..MAX_SEARCH_DAYS {
            if !self.cal.covers(d) {
                break;
            }
            if let Some(s) = self.session(d) {
                if s.open > at {
                    return Ok(s);
                }
            }
            d = d.checked_add(1.day()).map_err(|_| self.out_of_coverage())?;
        }
        Err(self.out_of_coverage())
    }

    fn out_of_coverage(&self) -> ToolError {
        ToolError::new(
            "out_of_coverage",
            format!("The {} calendar covers {}. No answer is given outside it.", self.code, self.cal.coverage_text()),
        )
    }

    fn session_json(&self, s: &Session) -> Value {
        let mut v = json!({
            "date": s.date.to_string(),
            "weekday": weekday_of(s.date),
            "opens_at_utc": fmt_utc(s.open),
            "closes_at_utc": fmt_utc(s.close),
            "opens_at_local": local_time_string(&self.zone, s.open),
            "closes_at_local": local_time_string(&self.zone, s.close),
            "early_close": s.early_close,
            "late_open": s.late_open,
        });
        if let Some(n) = &s.note {
            v["note"] = json!(n);
        }
        v
    }

    pub(crate) fn exchange_json(&self, requested: &str) -> Value {
        json!({ "requested": calendars::requested_code(requested), "code": self.code, "name": self.name, "timezone": self.tz })
    }

    fn local_clock(&self, ts: Timestamp) -> String {
        let t = local_time_string(&self.zone, ts);
        let abbr = self.zone.tz.to_offset_info(ts).abbreviation().to_string();
        format!("{} {abbr}", t.get(..16).unwrap_or(&t).replace('T', " "))
    }
}

pub(crate) fn scope_suffix(ex: &Exchange) -> String {
    ex.cal.scope_note.as_ref().map(|n| format!(" {n}")).unwrap_or_default()
}

fn resolve_at(at: Option<&str>, clock: Timestamp) -> Result<Timestamp, ToolError> {
    match at {
        None => Ok(clock),
        Some(s) => parse_instant("at", s),
    }
}

fn check_at(ex: &Exchange, at: Timestamp) -> Result<(), ToolError> {
    if ex.cal.covers(ex.local_date(at)) {
        Ok(())
    } else {
        Err(ex.out_of_coverage())
    }
}

/// Whether the exchange is open at `at` (default: the host clock).
pub fn market_status(exchange: &str, at: Option<&str>, clock: Timestamp) -> Result<Value, ToolError> {
    let ex = load(exchange)?;
    let at = resolve_at(at, clock)?;
    check_at(&ex, at)?;
    let today = ex.local_date(at);
    let session = ex.session(today);

    // state, reason, explanation head
    let (is_open, reason, closure_name, head): (bool, &str, Option<String>, String) = match &session {
        Some(s) if at >= s.open && at < s.close => (
            true,
            "regular_session",
            None,
            format!(
                "{} is open: the {}{} session runs {} to {}.",
                ex.code,
                today,
                if s.early_close { " early-close" } else { "" },
                ex.local_clock(s.open),
                ex.local_clock(s.close)
            ),
        ),
        Some(s) if at < s.open => (
            false,
            "before_open",
            None,
            format!("{} is closed: today's session has not opened yet and opens {}.", ex.code, ex.local_clock(s.open)),
        ),
        Some(s) => (
            false,
            "after_close",
            None,
            format!("{} is closed: today's session ended {}.", ex.code, ex.local_clock(s.close)),
        ),
        None => match ex.cal.day(today) {
            Day::Weekend => (
                false,
                "weekend",
                None,
                format!("{} is closed: {} {} is a weekend day.", ex.code, weekday_of(today), today),
            ),
            Day::Closed(n) => (
                false,
                "holiday",
                Some(n.to_string()),
                format!("{} is closed: {} {} is a market holiday ({n}).", ex.code, weekday_of(today), today),
            ),
            Day::Open => unreachable!("open day always has a session"),
        },
    };

    let next_open = if is_open { None } else if matches!(reason, "before_open") {
        session.clone()
    } else {
        Some(ex.next_open_after(at)?)
    };
    let mut latest = today;
    if let Some(n) = &next_open {
        latest = latest.max(n.date);
    }
    let (status, status_note) = status_for(latest, clock);

    let mut tail = String::new();
    if let Some(n) = &next_open {
        tail = format!(" Next open: {}.", ex.local_clock(n.open));
    }
    let mut out = json!({
        "exchange": ex.exchange_json(exchange),
        "at": fmt_utc(at),
        "state": if is_open { "open" } else { "closed" },
        "is_open": is_open,
        "reason": reason,
        "status": status,
        "explain": format!("{head}{tail} Regular session only; pre-market and after-hours are not modeled.{} {status_note}", scope_suffix(&ex)),
    });
    if let Some(n) = &ex.cal.scope_note {
        out["exchange_scope"] = json!(n);
    }
    if let Some(n) = closure_name {
        out["closure_name"] = json!(n);
    }
    if let Some(s) = &session {
        out["session"] = ex.session_json(s);
    }
    if is_open {
        let s = session.as_ref().expect("open implies session");
        out["next_close"] = json!({
            "closes_at_utc": fmt_utc(s.close),
            "closes_at_local": local_time_string(&ex.zone, s.close),
            "seconds_until_close": s.close.as_second() - at.as_second(),
        });
    }
    if let Some(n) = &next_open {
        out["next_open"] = ex.session_json(n);
        out["seconds_until_open"] = json!(n.open.as_second() - at.as_second());
    }
    crate::merge(&mut out, meta_with(clock, Some(&ex.cal)));
    Ok(out)
}

/// The next session open strictly after `at` (default: the host clock).
pub fn next_market_open(exchange: &str, at: Option<&str>, clock: Timestamp) -> Result<Value, ToolError> {
    let ex = load(exchange)?;
    let at = resolve_at(at, clock)?;
    check_at(&ex, at)?;
    let next = ex.next_open_after(at)?;
    let currently_open = ex
        .session(ex.local_date(at))
        .map_or(false, |s| at >= s.open && at < s.close);
    let (status, status_note) = status_for(next.date.max(ex.local_date(at)), clock);
    let mut why = String::new();
    if next.date != ex.local_date(at) {
        let mut d = ex.local_date(at);
        let mut skipped: Vec<String> = Vec::new();
        // Name the closed weekdays between now and the next session.
        let mut guard = 0;
        while d < next.date && guard < 40 {
            if let Day::Closed(n) = ex.cal.day(d) {
                if d > ex.local_date(at) || ex.session(d).is_none() {
                    skipped.push(format!("{d} {n}"));
                }
            }
            d = d.checked_add(1.day()).unwrap_or(next.date);
            guard += 1;
        }
        if !skipped.is_empty() {
            why = format!(" Skipped market holidays: {}.", skipped.join("; "));
        }
    }
    let mut out = json!({
        "exchange": ex.exchange_json(exchange),
        "after": fmt_utc(at),
        "currently_open": currently_open,
        "next_open": ex.session_json(&next),
        "seconds_until_open": next.open.as_second() - at.as_second(),
        "status": status,
        "explain": format!(
            "Next {} open after the given instant is {}.{}{} Regular session only.{} {status_note}",
            ex.code,
            ex.local_clock(next.open),
            if next.early_close { " That session closes early." } else { "" },
            why,
            scope_suffix(&ex)
        ),
    });
    if let Some(n) = &ex.cal.scope_note {
        out["exchange_scope"] = json!(n);
    }
    crate::merge(&mut out, meta_with(clock, Some(&ex.cal)));
    Ok(out)
}
