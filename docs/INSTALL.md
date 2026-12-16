# Installation

## Requirements

- A Linux server with Docker 24+ and Docker Compose v2 (x86_64 or arm64; a Raspberry Pi 5 works with `LUMI_WHISPER_MODEL=base`).
- An existing **Ollama** install reachable from the server, with a tool-calling model (`ollama pull llama3.1:8b` or `qwen2.5:7b`).
- For voice from browsers: HTTPS.

## 1. Configure

```bash
cp .env.example .env
openssl rand -base64 48        # paste into LUMI_SECRET_KEY
```

| Variable | Purpose |
|---|---|
| `LUMI_SECRET_KEY` | Encrypts stored credentials. **Keep it.** Losing it invalidates stored keys/tokens in backups. |
| `LUMI_ADMIN_PASSWORD` | First-boot admin password (random and logged if empty). |
| `LUMI_PUBLIC_URL` | URL users open. Used for the Spotify OAuth redirect. |
| `LUMI_OLLAMA_URL` / `LUMI_OLLAMA_MODEL` | Your Ollama. `http://host.docker.internal:11434` reaches Ollama on the Docker host. |
| `LUMI_WHISPER_MODEL` | `tiny`, `base`, `small` (default), `medium`, `large-v3-turbo`. |
| `LUMI_WIKIMEDIA_CONTACT` | URL or email sent to Wikimedia in the User-Agent (their API policy requires a contact). Defaults to `LUMI_PUBLIC_URL`. |

## 2. Start

```bash
docker compose up -d
docker compose logs backend | grep "FIRST BOOT"
```

The first boot prints the admin password (if not set), the first device's **agent token** and a **display pairing code**.

Models download on first use into the `models` volume: Whisper `small` is ~460 MB, Piper voices ~60 MB each.

## 3. HTTPS

Microphones only work on secure origins. Pick one:

- **Dokploy:** deploy the compose file as a *Compose* application, attach your domain to the `frontend` service on port 80, enable HTTPS. Don't publish other ports.
- **Built-in Caddy:** set `LUMI_DOMAIN` and run `docker compose --profile tls up -d` (ports 80/443 must reach the server; Caddy obtains certificates automatically).
- **Local network only, no domain:** set `LUMI_DOMAIN` to the server's LAN IP (e.g. `192.168.1.20`), `COMPOSE_PROFILES=tls`, `LUMI_HTTP_BIND=127.0.0.1` and `LUMI_PUBLIC_URL=https://<IP>`, then `docker compose up -d`. Caddy issues its own certificate. Browsers warn once (accept it), or install Caddy's root certificate on each device to remove the warning: `docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt ./lumi-root.crt`.
- **Your own proxy:** forward everything to `frontend:80`, including WebSocket upgrades on `/ws/`.

## 4. Dokploy notes

- Create a Compose application from this repository; Dokploy builds all images.
- Set the environment variables from `.env.example` in Dokploy's Environment tab.
- Volumes (`data`, `models`) persist across redeploys. Back them up, or use Admin → System → Backup.
- The **device profile** needs host networking and sound hardware. Run it on the display/speaker machines, not in a cloud VM (see [DEVICES.md](DEVICES.md)).

## 5. Spotify

### Playback (Spotify Connect, librespot)

1. Requires **Spotify Premium** (Free accounts can't use Connect receivers).
2. Run the device profile on the speaker machine. It advertises `_spotify-connect._tcp` over mDNS.
3. In the Spotify app on a phone/computer **on the same LAN/VLAN**, tap the device picker and choose your device. The app hands the device a reusable credential; no password is involved. It is cached in the `spotify-cache` volume so the device reconnects after restarts.

Network requirements for discovery:

- `network_mode: host` for `spotify-engine` (already set). Bridge networking blocks multicast.
- UDP **5353** (mDNS multicast `224.0.0.251`) and TCP **5354** (Zeroconf handshake) allowed between phones and the device.
- Phones and the device on the same subnet, or an mDNS reflector (e.g. Avahi `enable-reflector=yes`, or "mDNS" on UniFi/OpenWrt) across VLANs.
- Guest/"client isolation" Wi-Fi blocks discovery.

Verify from the device: `avahi-browse -rt _spotify-connect._tcp` and `curl 'http://127.0.0.1:5354/?action=getInfo'`.

### Search, playlists and queue (optional, Web API)

1. Create an app at <https://developer.spotify.com/dashboard>.
2. Add the redirect URI `https://<your domain>/api/integrations/spotify/callback`. Spotify only accepts HTTPS, or loopback `http://127.0.0.1:<port>`.
3. Set `LUMI_SPOTIFY_CLIENT_ID` (no secret needed; PKCE), restart the backend, then Admin → Integrations → **Link account**.
4. Apps in development mode only work for users you add under *User Management* in the Spotify dashboard.

## 6. ElevenLabs voice (optional, cloud)

Admin → Integrations → Voice: paste your API key (verified, then stored encrypted), pick a voice and model. `eleven_flash_v2_5` has the lowest latency and speaks English and Spanish. Each reply is sent to ElevenLabs and uses your character quota. If there's no key, no quota or no network, Lumi uses Piper (offline) automatically.

## 6b. Meta Muse AI (optional, cloud)

Admin → Integrations → **Meta Muse AI**: paste a Meta Model API key from <https://dev.meta.ai> (verified, then stored encrypted).

- **Assistant brain → Meta Muse** uses `muse-spark-1.3` (or Ember/Wonder) through Meta's OpenAI-compatible API, with the same tools as Ollama. *Thinking depth* trades answer quality for reply speed.
- **Speech recognition → Meta Muse Voice** sends each voice clip to `muse-voice-transcribe-1.0` (Spanish and English supported). If Meta fails, Whisper on your server takes over.
- Meta has no text-to-speech, so replies are still spoken by ElevenLabs or Piper.
- Use **Test** to check the key and see the reply latency. Without a key, Lumi uses Ollama and Whisper.

## 7. Local music and radio

Mount your library: `LUMI_MUSIC_DIR=/srv/music` (read-only at `/music`), then Admin → Integrations → Rescan. Radio uses the community radio-browser.info directory. Only HTTPS streams are listed, so they play on HTTPS displays.

## Updating

```bash
git pull && docker compose build && docker compose up -d
```

Data lives in volumes; the database schema is created/migrated at startup.
