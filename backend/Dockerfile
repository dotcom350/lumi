# syntax=docker/dockerfile:1.7
# Deno: yt-dlp needs a JavaScript runtime to solve YouTube's stream challenges;
# without it many videos resolve to throttled or missing formats.
FROM denoland/deno:bin AS deno

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
# ffmpeg remuxes YouTube video+audio into one stream for displays (services/streams.py)
RUN apt-get update && apt-get install -y --no-install-recommends curl ffmpeg fonts-dejavu-core && rm -rf /var/lib/apt/lists/* \
    && useradd -r -u 1000 -m lumi && mkdir -p /data && chown lumi /data
WORKDIR /app
COPY --from=deno /deno /usr/local/bin/deno
COPY requirements.txt .
RUN pip install -r requirements.txt
# Object detection on the cameras (services/detector.py): EfficientDet-Lite0 with its labels inside.
RUN mkdir -p /app/models && curl -fsSL -o /app/models/efficientdet_lite0.tflite \
      "https://tfhub.dev/tensorflow/lite-model/efficientdet/lite0/detection/metadata/1?lite-format=tflite" \
    && echo "2e04c53bfeac0ac2a30c057c7e2a777594ce39baaac35a92f74fb1e8c4fc4e0b  /app/models/efficientdet_lite0.tflite" | sha256sum -c -
COPY app ./app
USER lumi
ENV LUMI_DATA_DIR=/data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--no-access-log"]
