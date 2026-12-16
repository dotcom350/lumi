# syntax=docker/dockerfile:1.7
FROM rust:1-bookworm AS build
RUN apt-get update && apt-get install -y --no-install-recommends libasound2-dev libpulse-dev pkg-config && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY Cargo.toml Cargo.lock* ./
RUN mkdir src && echo 'fn main(){}' > src/main.rs && cargo build --release && rm -rf src
COPY src ./src
RUN touch src/main.rs && cargo build --release

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends libasound2 libpulse0 ca-certificates curl && rm -rf /var/lib/apt/lists/* \
    && useradd -r -u 1000 -G audio lumi && mkdir -p /data/spotify && chown -R lumi /data
COPY --from=build /src/target/release/lumi-spotify-engine /usr/local/bin/
USER lumi
ENV SPOTIFY_CACHE_DIR=/data/spotify RUST_LOG=info
EXPOSE 8300
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD curl -fsS http://127.0.0.1:8300/health || exit 1
ENTRYPOINT ["lumi-spotify-engine"]
