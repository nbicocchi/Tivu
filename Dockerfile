FROM python:3.13-slim-trixie

# FFmpeg serves both GPU backends; VAAPI drivers live in the image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg intel-media-va-driver mesa-va-drivers tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src/tivu/ src/tivu/
RUN pip install --no-cache-dir .

ENV XDG_CONFIG_HOME=/config \
    XDG_DATA_HOME=/data

ENTRYPOINT ["tivu"]
