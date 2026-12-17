# Devices (displays & speakers)

A device is any Linux machine with a screen and/or speaker and microphone: Raspberry Pi 4/5 with the official touchscreen, a mini PC on a TV, an old laptop. Phones, tablets and desktops can be **display-only**: open the URL and pair. No agent needed; tap-to-talk uses the browser microphone.

## 1. Register the device

Admin → Devices → **Add device**. Copy the **agent token** (shown once). Use **Pair display** to get a 6-digit code for the screen.

## 2. Run the device services

### Option A: Docker (simplest)

```bash
# on the device, in a checkout of this repo
cat > .env <<EOT
LUMI_DEVICE_TOKEN=<agent token>
LUMI_AGENT_SERVER_URL=https://lumi.example.home
LUMI_SPOTIFY_DEVICE_NAME=Kitchen
LUMI_SPOTIFY_BACKEND=pulseaudio      # or alsa
EOT
docker compose --profile device up -d spotify-engine device-agent
```

The containers use the host's PulseAudio/PipeWire socket (`/run/user/1000/pulse`) and `/dev/snd`. With a different desktop user ID, change `1000` in `docker-compose.yml`. Native mpv video is disabled in the container (it needs the display server). Use option B for that.

### Option B: native (recommended for kiosk displays)

```bash
sudo apt install python3-venv libportaudio2 mpv yt-dlp pulseaudio-utils bluez
python3 -m venv ~/lumi-agent && ~/lumi-agent/bin/pip install -r device-agent/requirements-voice.txt
# spotify-engine: build once (cargo build --release in spotify-engine/) or use the Docker service
```

`~/.config/systemd/user/lumi-agent.service`:

```ini
[Unit]
Description=Lumi device agent
After=network-online.target pipewire-pulse.service

[Service]
WorkingDirectory=%h/lumi/device-agent
Environment=LUMI_SERVER_URL=https://lumi.example.home
Environment=LUMI_DEVICE_TOKEN=<agent token>
ExecStart=%h/lumi-agent/bin/python -m agent
Restart=always

[Install]
WantedBy=default.target
```

`systemctl --user enable --now lumi-agent && loginctl enable-linger $USER`

## 3. Kiosk mode (Raspberry Pi OS Bookworm, Wayland)

```bash
chromium-browser --kiosk --noerrdialogs --disable-infobars --autoplay-policy=no-user-gesture-required \
  --enable-features=OverlayScrollbar "https://lumi.example.home/?kiosk=1"
```

- `?kiosk=1` requests fullscreen and a screen wake lock.
- `--autoplay-policy=no-user-gesture-required` lets radio/YouTube start from voice commands without a tap.
- Add it to `~/.config/labwc/autostart` (or `wayfire.ini` on older images).

## 4. Android tablets (Lumi kiosk app)

The server serves an Android app at **`https://<server>/APP`**. It shows only the display, full screen, and locks the tablet to it. Everything else is managed from **Admin → Kiosks**.

1. On the tablet (Android 7+), open `https://<server>/APP`, download the APK and install it.
2. **Recommended, once:** make the app device owner, so the lock is complete and needs no confirmation (no home, recents, notifications or status bar; the app is the home screen; screen stays on while charging; microphone granted; silent self-updates). The tablet must have **no accounts** added:
   ```bash
   adb shell dpm set-device-owner com.lumi.kiosk/.AdminReceiver
   ```
   Without it the app falls back to Android screen pinning, which asks for confirmation and can be left with Back + Recents.
3. Open the app. It finds the server by itself (last known address, then every host of the tablet's subnet on ports 443, 8443, 8080 and 80, asking `GET /api/kiosk/hello`), enrolls and **locks**.
4. In Admin → Kiosks, **approve** it and choose which device it shows. The server hands the tablet a display token for that device (same as pairing with a code). It appears under that device's displays.

From Admin → Kiosks you can lock/unlock, change the device it shows, set the screen brightness, reload the display, restart the app, update it to the APK the server serves, revoke it (back to the waiting screen), or **release** it (unlocks and drops device owner so it can be uninstalled). Changes reach the tablet within a second: it long-polls `POST /api/kiosk/poll`.

**Emergency exit on the tablet:** tap the top-left corner 7 times and enter the kiosk PIN (set it in Admin → Kiosks; it is checked on the tablet, so it works offline) or the admin password (checked by the server). That unlocks the tablet and opens a menu: Wi-Fi, search the server again, enter its address by hand, Android settings.

**HTTPS:** the app trusts publicly valid certificates. With Caddy's local CA (the `tls` profile on a LAN IP), Caddy publishes the CA certificate at `/APP/lumi-ca.crt` and the app pins it the first time it finds the server; it then accepts any certificate that CA issues, also at a new IP. Without a published CA it pins the server's certificate. The web view only proceeds past a certificate error when a native TLS handshake, checked this way, presents that same certificate.

**Building the app:** `docker compose build frontend` compiles `android/` (Android SDK in a build stage) and puts `lumi-kiosk.apk` and `version.json` under `/APP/`. Release builds are signed with `android/keystore/` (git-ignored; back it up with `.env`). Bump `lumiVersionCode`/`lumiVersionName` in `android/gradle.properties` for each release, then use **Update** in Admin → Kiosks. To create a keystore on a new checkout:

```bash
mkdir -p android/keystore && PASS=$(head -c 24 /dev/urandom | base64 | tr -dc A-Za-z0-9 | head -c 28)
docker run --rm -v "$PWD/android/keystore":/ks eclipse-temurin:17-jdk-jammy keytool -genkeypair -keystore /ks/lumi-kiosk.jks \
  -storetype PKCS12 -alias lumi-kiosk -keyalg RSA -keysize 3072 -validity 18250 -storepass "$PASS" -keypass "$PASS" -dname "CN=Lumi Kiosk"
printf 'storeFile=lumi-kiosk.jks\nstorePassword=%s\nkeyAlias=lumi-kiosk\nkeyPassword=%s\n' "$PASS" "$PASS" > android/keystore/keystore.properties
```

## Audio tips

- **Echo cancellation** (so the assistant hears you over music): load PipeWire/PulseAudio echo-cancel and select the cancelled source as the input device in Admin → Devices:
  `pactl load-module module-echo-cancel aec_method=webrtc source_name=lumi_ec sink_name=lumi_ec_sink`
  Browsers apply echo cancellation automatically for tap-to-talk.
- **Ducking** lowers Spotify/mpv/browser audio while the assistant listens or speaks (Admin → Audio).
- **Mic privacy:** the microphone switch in Admin → Devices (or the display) closes the input stream on the agent; displays show a red "Microphone off" indicator.

## Brightness & display power

- Brightness writes `/sys/class/backlight/*/brightness`. Allow the user to write it with a udev rule:
  `SUBSYSTEM=="backlight", RUN+="/bin/chmod 666 /sys/class/backlight/%k/brightness /sys/class/backlight/%k/bl_power"`
- "Put the display to sleep" blacks out the UI and turns the panel off via `wlr-randr`, `xset dpms` or `bl_power`. Playback continues.

## Custom wake words

Train a model with openWakeWord's notebook, copy the `.onnx` to the device, and add its path in Admin → Voice → Custom models. Built-in words: *Hey Jarvis*, *Alexa*, *Hey Mycroft*.
