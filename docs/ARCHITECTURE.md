# Architecture

```
                       ┌───────────────────────── server (Docker) ──────────────────────────┐
 Browser displays ───► │ frontend (nginx: SPA + /api,/ws proxy) ──► backend (FastAPI, SQLite) │──► Ollama (yours)
 (touch, TV, phone)    │                                              │        │             │──► Open-Meteo
                       │                                voice-engine ◄┘        │             │──► Wikimedia Commons
                       │             (Faster Whisper STT, Piper TTS)           │             │──► ElevenLabs (optional)
                       └───────────────────────────────────────────────────────┼─────────────┘──► Spotify Web API (optional)
                                                                  WebSocket /ws/agent
                       ┌──────────────────────── each device (Linux) ──────────┼─────────────┐
                       │ device-agent (Python) ────────────────────────────────┘             │
                       │   mic → OpenWakeWord → VAD → upload; reply playback; ducking        │
                       │   mpv + yt-dlp (native video); bluetoothctl; backlight; volume     │
                       │        │ HTTP + WS (localhost only)                                  │
                       │ spotify-engine (Rust, librespot) ◄── Spotify app (Zeroconf, LAN)     │
                       └──────────────────────────────────────────────────────────────────────┘
```

## Services

| Service | Where | Responsibility |
|---|---|---|
| `frontend` | server | Static display (`/`) and admin (`/admin`) apps; reverse proxy to the backend |
| `backend` | server | Auth, settings, devices, media orchestration, search, assistant + tool execution, timers, weather, wallpapers, WebSocket hub |
| `voice-engine` | server | `POST /stt` (Faster Whisper, ffmpeg decoding, en/es detection), `POST /tts` (Piper, voices downloaded on demand) |
| `spotify-engine` | device | librespot Spotify Connect receiver; REST control + WebSocket state/spectrum on `127.0.0.1:8300`; Zeroconf on `:5354` |
| `device-agent` | device | Bridges the engine to the server, runs the voice loop, mpv, and host integrations via allow-listed RPC |

## Where media plays

| Provider | Player | Real state comes from |
|---|---|---|
| Spotify | librespot on the device | librespot `PlayerEvent`s (track, playing/paused, position, volume, shuffle, repeat) |
| YouTube (embed) | Official IFrame player in the display that owns playback | IFrame API (`getCurrentTime`, `getPlayerState`) |
| YouTube (native) | mpv + yt-dlp on the device | mpv JSON-IPC property observers |
| Radio / local | `<audio>` in the display | Media element events |

Positions are reported as `(position_ms, position_ts)` anchors and extrapolated only while `status == playing`. Every real event re-anchors them.

When one provider starts, the hub pauses or stops the others (automatic Spotify ⇄ YouTube hand-over).

## Realtime protocol (JSON over WebSocket)

Display (`/ws/display?token=`) receives `snapshot`, `settings`, `device`, `media`, `assistant`, `timers`, `timer_done`, `levels`, `mic`, `navigate`, `display`, `player`, `playback_owner`. It sends `ping`, `player_state`, `assistant_state`, `levels`.

Agent (`/ws/agent?token=`) sends `hello` (capabilities), `spotify_state`, `mpv_state`, `levels`, `assistant_state`, `mic`, `rpc_result`. It receives `welcome`, `settings`, `config`, `mic`, `timer_done`, `rpc`.

RPC methods are allow-listed on both ends (`spotify.*`, `mpv.*`, `audio.*`, `bluetooth.*`, `system.*`, `voice.listen`, `wakeword.*`).

## Kiosk tablets

The Android app (`android/`, served at `/APP`) is a full-screen web view of the display plus a native worker. Public endpoints: `GET /api/kiosk/hello` (discovery probe) and `POST /api/kiosk/enroll` (returns a kiosk token). With that token it long-polls `POST /api/kiosk/poll` (up to 25 s), reporting its state (lock mode, device owner, battery, app version, which device its display token belongs to) and receiving the desired state (`rev`, `lock`, `brightness`, `device`) plus one-shot `commands` (`reload`, `restart_app`, `update`, `release`). Admin changes bump `rev` and wake the waiting poll.

A kiosk token only allows polling. The display token, the credential for everything else, is issued only to an approved kiosk assigned to a device, and is revoked when it is unassigned, revoked or deleted.

## Assistant pipeline

1. Wake word (OpenWakeWord, on the device) → chime → music ducked.
2. Recording ends on ~0.9 s of silence (adaptive energy VAD). Real mic levels stream to the display orb.
3. `voice-engine` transcribes with Faster Whisper, restricted to English/Spanish.
4. The backend calls Ollama `/api/chat` with tool schemas (`play_music`, `play_playlist`, `play_youtube`, `play_radio`, `media_control`, `set_volume`, `now_playing`, `get_weather`, `get_time`, `set_timer`, `cancel_timer`, `show_screen`, `display_sleep`). Tool results, including errors, go back to the model, so it never claims an action that failed. Room names ("in the kitchen") resolve to devices.
5. The reply is synthesized (ElevenLabs → Piper fallback) as WAV, played by whichever side recorded, with real output levels driving the orb.

## Security model

- Admin: password (scrypt) → opaque session tokens (hashed in SQLite), login rate limiting.
- Devices: per-device agent token; displays get their own tokens through 6-digit, single-use, 10-minute pairing codes. Tokens are stored hashed. Rotating a token disconnects everything using it.
- Devices can only control themselves (voice commands may target rooms; that is resolved server-side).
- Secrets (Spotify refresh token, ElevenLabs and Ollama keys) are encrypted with a key derived from `LUMI_SECRET_KEY`.
- Only `frontend` publishes a port. Backend and voice engine are internal. The Spotify engine control API binds to `127.0.0.1`.
- The artwork proxy only fetches public HTTPS hosts (private/loopback addresses rejected).
