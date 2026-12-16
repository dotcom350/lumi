# syntax=docker/dockerfile:1.7
# Device agent. Needs host audio (ALSA /dev/snd or a PulseAudio/PipeWire socket);
# see docs/DEVICES.md. Running it natively with systemd is equally supported.
FROM python:3.11-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends \
      libportaudio2 libasound2-plugins pulseaudio-utils alsa-utils mpv bluez curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install "yt-dlp>=2025.1.1"
WORKDIR /app
COPY requirements.txt requirements-voice.txt ./
RUN pip install -r requirements-voice.txt \
    && python -c "import openwakeword; openwakeword.utils.download_models(model_names=['hey_jarvis','alexa','hey_mycroft'])"
COPY agent ./agent
CMD ["python", "-m", "agent"]
