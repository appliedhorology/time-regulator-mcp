//! IANA zones compiled by `tools/build_tzdata.py` and embedded as one blob.
//!
//! Layout: magic, u32 count, index of (name, offset, len), TZif data.

use jiff::tz::TimeZone;

static BLOB: &[u8] = include_bytes!("../data/tzdb.bin");
static VERSION_FILE: &str = include_str!("../data/TZDATA_VERSION");

const MAGIC: &[u8; 8] = b"TRMTZ1\0\0";

/// IANA release the blob was compiled from, for example "2026e".
pub fn version() -> &'static str {
    VERSION_FILE.trim()
}

pub struct Zone {
    pub name: &'static str,
    pub tz: TimeZone,
}

struct Entry {
    name: &'static str,
    offset: usize,
    len: usize,
}

fn u32_at(b: &[u8], i: usize) -> usize {
    u32::from_le_bytes([b[i], b[i + 1], b[i + 2], b[i + 3]]) as usize
}

/// Walk the index. Returns entries and the start of the data section.
fn entries() -> (Vec<Entry>, usize) {
    assert!(&BLOB[..8] == MAGIC, "bad tzdb blob");
    let count = u32_at(BLOB, 8);
    let mut i = 12;
    let mut out = Vec::with_capacity(count);
    for _ in 0..count {
        let n = BLOB[i] as usize;
        let name = std::str::from_utf8(&BLOB[i + 1..i + 1 + n]).expect("utf8 zone name");
        i += 1 + n;
        out.push(Entry { name, offset: u32_at(BLOB, i), len: u32_at(BLOB, i + 4) });
        i += 8;
    }
    (out, i)
}

/// Exact, case-sensitive lookup by IANA name (including links).
pub fn lookup(name: &str) -> Option<Zone> {
    let (list, base) = entries();
    let e = list.binary_search_by(|e| e.name.cmp(name)).ok().map(|i| &list[i])?;
    let bytes = &BLOB[base + e.offset..base + e.offset + e.len];
    let tz = TimeZone::tzif(e.name, bytes).ok()?;
    Some(Zone { name: e.name, tz })
}

pub fn names() -> Vec<&'static str> {
    entries().0.into_iter().map(|e| e.name).collect()
}
