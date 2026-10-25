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
```

Timezone data is IANA tzdata compiled by `tools/build_tzdata.py` into
`core/data/tzdb.bin`. To move to a newer release run
`python3 tools/build_tzdata.py`, then the tests. `--verify` rebuilds the locked
release and checks it matches what is committed.
