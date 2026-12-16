# Development

```
backend/         FastAPI app (app/), tests (tests/)
frontend/        React app: src/display (smart display), src/admin (dashboard), src/components, src/lib
spotify-engine/  Rust + librespot Spotify Connect receiver
voice-engine/    Faster Whisper + Piper HTTP service
device-agent/    Python agent for devices
```

## Backend

```bash
cd backend && python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
LUMI_DATA_DIR=./.data LUMI_ADMIN_PASSWORD=dev uvicorn app.main:app --reload
pytest -q
```

Tests cover auth, pairing, device scoping, the agent RPC round-trip, assistant tool calling (Ollama mocked with respx), failure reporting and Spanish fallbacks.

## Frontend

```bash
cd frontend && npm install
LUMI_BACKEND=http://localhost:8000 npm run dev    # proxies /api and /ws
npm test && npm run build
```

`/` is the display (needs a device or display token: `/?token=<agent token>` works in development), `/admin` is the dashboard.

## Spotify engine

```bash
cd spotify-engine && cargo build
SPOTIFY_DEVICE_NAME="Lumi Dev" SPOTIFY_CACHE_DIR=./.cache SPOTIFY_BACKEND=pulseaudio cargo run
curl localhost:8300/state
```

`Cargo.lock` pins `vergen 9.0.x` / `vergen-gitcl 1.0.7`. Newer `vergen` releases break the librespot-core 0.8 build script.

## Voice engine

```bash
docker build -t lumi-voice voice-engine && docker run -p 8200:8200 -e WHISPER_MODEL=tiny lumi-voice
curl -X POST localhost:8200/tts -H 'content-type: application/json' -d '{"text":"Hola","voice":"es_ES-davefx-medium"}' -o hola.wav
curl -X POST localhost:8200/stt -F file=@hola.wav
```

## Conventions

- No simulated state: UI state comes from real player events. Unsupported features return clear errors instead of pretending.
- Every interactive element has an accessible label and a 44 px minimum target.
- Respect `prefers-reduced-motion`; heavy effects are disabled in lite mode.
