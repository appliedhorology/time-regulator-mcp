# Local stdio build of the Time Regulator MCP server. It makes no network calls.
#   docker build -t time-regulator-mcp https://github.com/appliedhorology/time-regulator-mcp.git
#   docker run -i --rm time-regulator-mcp
FROM debian:trixie-slim AS build
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl build-essential ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
ENV PATH="/root/.cargo/bin:${PATH}"
WORKDIR /src
COPY . .
RUN cargo build --release --locked -p trm-core --bin time-regulator-mcp

FROM debian:trixie-slim
COPY --from=build /src/target/release/time-regulator-mcp /usr/local/bin/time-regulator-mcp
USER 65534:65534
ENTRYPOINT ["time-regulator-mcp"]
