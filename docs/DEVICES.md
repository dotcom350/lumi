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
