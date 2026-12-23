# Lumi

A self-hosted smart display and voice assistant with an Apple-inspired Liquid Glass interface. It plays Spotify (as a real Spotify Connect receiver), YouTube, internet radio and your own music library, and answers voice commands in English and Spanish ("Hey Jarvis").

When idle it shows an ambient clock with weather and calendar over freely licensed Wikimedia Commons photography. While music plays it becomes a full-screen player with album-art backgrounds. Videos get a clean full-screen view. When you talk to it, a glass orb reacts to your voice.

Everything runs on your own hardware. Cloud AI services are optional and only used when you save their key; each has an automatic fallback down to fully local engines (Faster Whisper, Piper, Ollama).

| Part | Technology |
|---|---|
| Display & admin UI | React, TypeScript, Vite, Tailwind, shadcn/ui (Radix), Motion, Lucide |
| Backend API | Python, FastAPI, SQLite, WebSockets |
| Spotify engine | Rust, Axum, **librespot 0.8** (Spotify Connect, Zeroconf) |
| YouTube | yt-dlp; official IFrame player, "direct" HLS stream through Lumi, or native mpv on the device |
| Wake word | OpenWakeWord: in the browser of a display (iPad, tablet) or on a device agent |
| Speech-to-text | NVIDIA Whisper large-v3 → OpenRouter Whisper large-v3 → Gemini → Meta → local Faster Whisper (`voice-engine`) |
| Text-to-speech | NVIDIA Magpie → OpenRouter free voice → ElevenLabs → Fish Audio → Gemini → local Piper |
| Language model | ChatGPT (Sign in with ChatGPT) → NVIDIA → OpenRouter → Gemini → OmniRoute → Meta → Ollama, with tool calling |
| Weather | Open-Meteo |
| Wallpapers | Wikimedia Commons Featured Pictures (cached locally, with attribution) |
| Deployment | Docker Compose (Dokploy-compatible) |

## Quick start (fresh install)

```bash
cp .env.example .env          # set LUMI_SECRET_KEY, LUMI_ADMIN_PASSWORD, LUMI_PUBLIC_URL, LUMI_DOMAIN
docker compose up -d          # backend, frontend, voice engine (+ Caddy when COMPOSE_PROFILES=tls)
docker compose logs backend | grep "FIRST BOOT"   # agent token + display pairing code
```

Open `https://<server>/admin`, sign in, then open `https://<server>/` on a display and enter the pairing code.

To make the **same machine** a speaker/display (Spotify Connect receiver, microphone, wake word), put the agent token in `.env` as `LUMI_DEVICE_TOKEN` and run `docker compose --profile device up -d`.

Browsers only allow microphone access over **HTTPS** (or on `localhost`). Use the `tls` profile (Caddy), Dokploy/Traefik, or your own reverse proxy.

---

## Migrating to another PC

> **Resumen en español:** copia la carpeta del proyecto (con `.env`) y el volumen `lumi_data` al PC nuevo, cambia la IP vieja por la nueva en `.env`, ejecuta `docker compose up -d --build`, abre `https://<IP nueva>/admin`, y vuelve a emparejar el iPad (Admin → Devices → pairing code). **No cambies `LUMI_SECRET_KEY`**: con otra clave se pierden las claves de API guardadas y la sesión de ChatGPT. El PC nuevo debe tener un procesador con **AVX2** (si es una máquina virtual, tipo de CPU "host"), o la transcripción local será muy lenta.

### What has to move

| What | Where | Needed? |
|---|---|---|
| Project folder (code, `docker-compose.yml`, `proxy/`, `music/`) | this directory | yes |
| `.env` (admin password, `LUMI_SECRET_KEY`, URLs) | this directory, git-ignored | **yes, exactly as is** |
| Volume `lumi_data` (SQLite: settings, devices, display tokens, encrypted API keys, ChatGPT session, wallpapers, cache) | Docker volume | **yes** |
| Volume `lumi_caddy-data` (Caddy's local CA and certificates) | Docker volume | recommended: keeps the same root CA, so a display that trusted it keeps trusting it |
| Volume `lumi_models` (Whisper and Piper models) | Docker volume | optional: re-downloaded on first use (~0.6 GB) |
| `frontend/node_modules`, `__pycache__`, `.venv`, `spotify-engine/target` | build output | no: rebuilt by Docker |

API keys live **only** in the database, encrypted with a key derived from `LUMI_SECRET_KEY` (or `/data/secret.key` when that variable is empty). The database and `.env` must travel together.

### Steps

On the **old** PC (from the project folder):

```bash
docker compose stop backend                       # consistent SQLite copy
for v in data caddy-data models; do
  docker run --rm -v lumi_$v:/v -v "$PWD/..":/out alpine tar czf /out/lumi_$v.tgz -C /v .
done
docker compose start backend
tar czf ../lumi-project.tgz --exclude=frontend/node_modules --exclude='*/__pycache__' --exclude='*/.venv' --exclude=spotify-engine/target .
```

Copy `lumi-project.tgz` and the three `lumi_*.tgz` files to the new PC, then:

```bash
mkdir -p ~/lumi && cd ~/lumi && tar xzf /path/to/lumi-project.tgz
for v in data caddy-data models; do
  docker volume create lumi_$v
  docker run --rm -v lumi_$v:/v -v /path/to:/in alpine tar xzf /in/lumi_$v.tgz -C /v
done
# Edit .env: replace the OLD server IP with the NEW one in LUMI_PUBLIC_URL, LUMI_DOMAIN and LUMI_AGENT_SERVER_URL.
# Keep LUMI_SECRET_KEY and LUMI_ADMIN_PASSWORD unchanged.
docker compose up -d --build
docker compose ps                                  # backend must be "healthy"
```

The compose project name is `lumi` (set in `docker-compose.yml`), so volumes are always named `lumi_data`, `lumi_models`, `lumi_caddy-data`.

### After the move

1. **Admin:** open `https://<NEW_IP>/admin` and sign in with `LUMI_ADMIN_PASSWORD`.
2. **Check the services:** Admin → Integrations has a test button for the brain, speech recognition and voice. Expected: brain `chatgpt`; speech recognition from a cloud provider in about 1 s; voice from a cloud provider or Piper.
3. **Re-pair the iPad when the address changed:** its display token is stored per site address in the browser. Go to Admin → Devices → "Living Room Display" → pairing code, open `https://<NEW_IP>/` on the iPad, accept the certificate warning (or install Caddy's root certificate from `lumi_caddy-data:/caddy/pki/authorities/local/root.crt`), and enter the code. Tap the screen once so the browser allows the microphone and audio.
4. **CPU check:** `grep -o -w avx2 /proc/cpuinfo | head -1` must print `avx2`. Without it (for example a VM with the generic "QEMU Virtual CPU" type), local Whisper takes 6–20 s per command; with AVX2 it should be several times faster. In Proxmox: VM → Hardware → Processors → Type: `host`.
5. **Ollama** (last-resort brain) is not part of this stack: point `LUMI_OLLAMA_URL` at an Ollama install on the new PC, or leave it; the cloud brains come first.

---

## Current state (December 2026)

The main display is an **iPad running Chrome (WebKit)**, paired as "Living Room Display". It listens for "Hey Jarvis" in the browser. It plays YouTube in `direct` mode, where Lumi streams HLS. On iOS the video plays muted and its sound comes from a raw PCM stream through Web Audio, because iOS ignores `volume` on media elements. That way voice commands can change the volume.

Assistant configuration (Admin → Integrations):

| Function | Selected | Status |
|---|---|---|
| Brain | ChatGPT via **Sign in with ChatGPT** (the user's plan); model automatic → `gpt-5.6-luna` (fastest measured, ~1.1 s), reasoning `none` | working |
| Speech recognition | NVIDIA Whisper large-v3 | **NVIDIA key rejected (HTTP 403) since 2026-12-16**: needs a new key from build.nvidia.com |
| Speech backup | OpenRouter `openai/whisper-large-v3` | key saved; free account: **audio needs at least $0.50 credit** (HTTP 402) |
| Voice | NVIDIA Magpie (Leo / Diego) | key rejected → falls back to OpenRouter's free HeyGen "Gareth" voice → Piper |
| Brain backup | OpenRouter `nvidia/nemotron-3.5-lightning` | working on the free account |

**Since 2026-12-22 the default is Live mode** (Admin → Voice assistant → Conversation mode). The tablet ("Kitchen", Lumi kiosk app) talks to **Gemini Live** (`gemini-4-live`) through the server: speech streams both ways, the first audio comes back in about 0.7 s, and you can interrupt it. The Gemini key is on the **free tier**, so the classic Gemini voice is limited to 10 requests a day; Live has its own quota. Classic mode (record → transcribe → think → speak, providers in the table above) is kept as the fallback.

- **Wake name:** Admin → Voice assistant → Wake name. The display catches short bursts of speech, and the server's local Whisper `tiny` checks them for the name (about 0.5–1.3 s). The same check confirms the built-in wake words, so clicks and keyboards don't wake it.
- **Skills:** Admin → Skills. These are webhooks with a name, a "when to use it" sentence and JSON field mapping. The assistant gets a `run_skill` tool listing them, calls the webhook and reads the mapped fields.
- **Gemini Live + `thinkingConfig` breaks tool calls** (it answers "system error" instead of calling the tool). Live therefore runs without a thinking level.

Facts that save time:

- **Responses are slow when speech recognition is local.** The other steps are fast: about 1 s to think and act, and a 0.8 s end-of-speech wait. A command takes about 2–3 s in total with a cloud recognizer, and 8–20 s with local Whisper on a CPU without AVX2.
- **ChatGPT cannot transcribe.** OpenAI refuses `/v1/audio/transcriptions` with the Sign in with ChatGPT token (401 `rejected_by_access_enforcement`). Speech must come from NVIDIA, OpenRouter, Gemini, Meta or local Whisper.
- **Rejected services are skipped for 5 minutes.** A provider that refuses its key or has no credit is passed over, so each turn doesn't wait for the same refusal again.
- **Plain successful actions skip the second model round.** Volume, play, pause, unnamed timers and screen changes are confirmed directly ("Volumen al 50 por ciento, señor.").
- **The ElevenLabs account was blocked by ElevenLabs** ("unusual activity"): it is tried only after the voices above.

---

## Instructions for AI assistants working on this project

Read this section before changing anything. The owner writes informal Spanish and usually tests on the iPad; answer in Spanish.

### Rules

1. **Never print, log, commit or echo secrets.** That covers `.env` values (`LUMI_SECRET_KEY`, `LUMI_ADMIN_PASSWORD`, `LUMI_DEVICE_TOKEN`), API keys, tokens and the ChatGPT session. Read the admin password from the container (`docker compose exec -T backend printenv LUMI_ADMIN_PASSWORD`) straight into a variable. API keys are saved through Admin → Integrations, or the `PUT /api/admin/integrations/<provider>/key` endpoints, which verify them and store them encrypted. When a user pastes a key in a chat, store it that way and recommend they rotate it.
2. **Never change `LUMI_SECRET_KEY`** or delete the `lumi_data` volume: every saved key and session would become unreadable.
3. **Don't test on the user's display.** Create a temporary device (Admin → Devices, or `POST /api/admin/devices`), pair it in a headless browser, and delete it afterwards. Stop only processes you started.
4. **Keep the "no simulated state" convention.** UI state comes from real player events; unsupported features return clear errors.
5. **Confirm before outward-facing or irreversible actions**: publishing, deleting data, buying credits, changing accounts.

### Code map

```
backend/app/services/assistant.py   voice pipeline: transcript → brain (tool calling) → actions → spoken reply;
                                    brain fallback order, quick confirmations, follow-up "IGNORE" filter, language guess
backend/app/services/speech.py      speech recognition / voice provider order, rejected-key skipping, Piper/Whisper calls
backend/app/services/chatgpt.py     Sign in with ChatGPT (OAuth + PKCE), Responses API, model choice (FAST_MODELS)
backend/app/services/nvidia.py      NVIDIA chat (OpenAI-compatible) + Whisper / Magpie over Riva gRPC
backend/app/services/openrouter.py  OpenRouter backup for NVIDIA: Whisper large-v3, Nemotron, free voices
backend/app/services/gemini_live.py live conversation: display socket <-> Gemini Live (audio both ways, tools, end_conversation)
backend/app/services/skills.py      skills: webhooks + JSON field mapping, the run_skill tool, encrypted headers
backend/app/services/wake_check.py  wake by name / confirming wake words with the local Whisper "tiny"
backend/app/services/streams.py     YouTube resolve (yt-dlp), HLS remux, raw PCM for iOS, radio relay
backend/app/routers/api.py, admin.py   HTTP API (display/devices) and admin API
frontend/src/display/               the display: Assistant.tsx (wake word, recording, conversation), live.ts (Live mode),
                                    BrowserPlayer.tsx (audio/video, PCM follower, ducking, video controls),
                                    MusicPlayer.tsx (player screen), pcm/ (Web Audio PCM stream + follower)
frontend/src/admin/                 admin dashboard (IntegrationsPage.tsx: AI, speech, voice providers)
voice-engine/app/main.py            local Faster Whisper (+ "tiny" for English/Spanish detection) and Piper
```

### Build, test, deploy

```bash
# Backend tests (throwaway container from the built image; ~15 s)
cd backend && docker run --rm -v $PWD:/src:ro --entrypoint sh lumi/backend:latest -c \
  'cp -r /src /tmp/b && cd /tmp/b && pip install -q --user -r requirements-dev.txt >/dev/null 2>&1; python -m pytest -q -p no:cacheprovider'

# Frontend type check + tests (node:22 container; run `npm ci` inside if node_modules is missing)
cd frontend && npx tsc -b && npx vitest run

# Deploy a change
docker compose up -d --build backend        # or frontend / voice-engine
docker compose ps                           # wait for "healthy"
```

### Diagnosing "it's slow" or "it doesn't hear me"

```bash
docker compose logs backend --since 30m | grep -E "heard on|replied on|recognition failed|TTS failed|ignored on|media_audio"
docker compose logs voice-engine --since 30m | grep stt
```

- `heard on <device> (<provider>, <ms> ms)` shows who transcribed and how long it took. `whisper` means local, which is slow on CPUs without AVX2. The fix is a working cloud key, not changes to the brain.
- `replied on …` minus `heard on …` is the time the brain took, including tools.
- `nvidia … rejected the API key` means the key needs replacing; `OpenRouter … needs credits` means the account needs a balance.
- `display wake word near_miss … score=…` means the wake word was close but under the threshold. Sensitivity is in Admin → Voice, and the threshold is lowered automatically while media plays.
- `media_audio detail=…` is the iPad's own report on YouTube/radio sound and sync for the PCM path.

## Documentation

- [docs/INSTALL.md](docs/INSTALL.md): installation, Dokploy, HTTPS, Spotify, ElevenLabs, Ollama
- [docs/DEVICES.md](docs/DEVICES.md): Raspberry Pi / Linux display setup, audio, kiosk mode, the device agent
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): services, data flow, protocols, security model
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md): local development and tests

## What is and isn't supported (honest list)

- **Spotify playback needs Spotify Premium.** Accounts sign in by picking the device in the official Spotify app (Zeroconf). Lumi never asks for or stores a Spotify password.
- librespot provides playback, transport, volume, seek, shuffle, repeat and loading playlists/albums/tracks. **Catalog search, your playlist list and the queue** come from the Spotify Web API and need your own Spotify developer app (`LUMI_SPOTIFY_CLIENT_ID`). Without it, Spotify still works from the Spotify app and by voice for transport commands ("pause", "next").
- **YouTube Music** has no dedicated integration. Music requests routed to YouTube search for official music videos.
- **iOS volume:** iPad/iPhone browsers ignore volume on media elements, so Lumi routes YouTube, radio and local music sound through Web Audio as raw PCM. This doesn't apply to Spotify, which plays on a device agent.
- Picture-in-picture for YouTube is an in-app floating window (browsers don't allow system PiP for cross-origin iframes).
- Bluetooth, backlight, display power and output volume control depend on the device's OS tools (`bluetoothctl`, `/sys/class/backlight`, `wlr-randr`/`xset`, `pactl`/`amixer`). Missing tools produce a clear error.
