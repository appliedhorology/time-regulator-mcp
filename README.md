# time-regulator-mcp

Time you can audit, for AI agents. MCP server and API for current time, timezones, business days, and market calendars.

Work in progress.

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
