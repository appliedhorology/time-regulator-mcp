# time-regulator-mcp

Time you can audit, for AI agents. MCP server and API for current time, timezones, business days, and market calendars.

Work in progress. Private beta indefinitely.

## Development

```
cargo test -p trm-core --release                 # unit and protocol tests
cargo build --release -p trm-core --bin engine_eval
python3 tests/oracle/differential.py             # engine vs Python zoneinfo, every zone, 1970-2100
python3 tests/oracle/differential.py --quick     # subset
worker-build --release                           # Worker bundle (build/)
# The oracle scripts rebuild engine_eval themselves and refuse a stale binary;
# set TRM_NO_REBUILD=1 to skip the build and only check freshness.

python3 -m venv .venv && .venv/bin/pip install -r tools/requirements.txt
.venv/bin/python tests/oracle/calendars_differential.py   # calendars vs holidays and exchange_calendars, 1990-2040
python3 tests/oracle/official_schedules.py                # NYSE and Nasdaq vs their published schedules
python3 tests/oracle/official_euronext.py                 # Euronext venues vs Euronext's published calendars
python3 tests/oracle/official_lse.py                      # London Stock Exchange and UK bank holidays vs official sources
python3 tests/oracle/official_xetra.py                    # Xetra vs Deutsche Boerse trading calendars
python3 tests/oracle/official_tsx.py                      # Toronto Stock Exchange and Ontario holidays vs TMX announcements
python3 tests/oracle/official_holidays.py                  # national holidays (US, EU) vs government and central-bank sources
.venv/bin/python -m unittest tests/oracle/test_engine_freshness.py   # oracle scripts cannot run on a stale engine binary
```

Timezone data is IANA tzdata compiled by `tools/build_tzdata.py` into
`core/data/tzdb.bin`. To move to a newer release run
`python3 tools/build_tzdata.py`, then the tests. `--verify` rebuilds the locked
release and checks it matches what is committed.

Calendar data (holidays for the US, the UK (England and Wales), Canada (Ontario) and EU member states, NYSE, Nasdaq, Euronext, London, Xetra and Toronto
sessions) is exported by `tools/export_calendars.py` into
`core/data/calendars/`. Re-run it to refresh, then run the tests;
`--check` confirms the committed data matches a fresh export. Third-party data
notices are in `THIRD_PARTY_NOTICES.md`.

Calendar scope notes: `GB` is the England and Wales bank holiday list (Scotland and
Northern Ireland are not modeled). `CA` is Ontario's public holidays (federal and other
provinces are not modeled). `CA` moves New Year's Day, Christmas Day and Boxing Day to the
next weekday but does not move Canada Day when it falls on a weekend; the Toronto Stock
Exchange (`XTSE`) closes on the next weekday for Canada Day too, and on both 26 and 27
December when Christmas Day is a Sunday. `XETR` and the other exchanges keep their own
trading calendars apart from the national holiday lists. These notes also appear in the
`explain` and `calendar_scope` / `exchange_scope` fields.

Official-source verification of national holidays: 22 countries are compared with
official government, gazette or central-bank sources (`tests/oracle/official_holidays.py`,
fixtures with source URLs and SHA-256 hashes in `tests/official/holidays/`): the US and
21 of the 27 EU members (AT, BE, CY, CZ, DE, DK, ES, FR, GR, HR, IE, IT, LU, LV, MT, NL,
PL, RO, SE, SI, SK). Years verified differ by country, from one year to 1990-2040 where
the source is a statute. Every difference is listed in
`tests/official/holidays/known_differences.json` with its explanation and whether it has
official evidence; 19 of them (FR 2, GR 9, LV 8) are explained without official
evidence. Six EU members are not verified, because no official source could be
retrieved by program:

- BG: lex.bg answers 403 and is not official; parliament.bg and dv.parliament.bg refused or timed out.
- EE: Riigi Teataja and eesti.ee serve JavaScript pages with no text.
- FI: there is no single holiday statute (only Independence Day has its own law), Finlex serves JavaScript pages, and no official dated list was found.
- HU: njt.hu resets the connection and net.jogtar.hu is commercial; the decree naming the 2026 swaps was found but could not be retrieved.
- LT: e-tar.lt, e-seimas.lrs.lt and vdi.lrv.lt return 403.
- PT: Diario da Republica serves JavaScript pages and the PGDL page has only an index.

Holidays for these six come from the `holidays` library only. History before the years
verified, in every country, also rests on the library.
