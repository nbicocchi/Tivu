FROM python:3.13-slim-trixie

# FFmpeg serves both GPU backends; VAAPI drivers live in the image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg intel-media-va-driver mesa-va-drivers tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src/tivu/ src/tivu/
# Keep Tivu's dependencies separate from the base image's Python.
RUN python -m venv /opt/venv \
    && /opt/venv/bin/python -m pip install --no-cache-dir .

ENV PATH="/opt/venv/bin:${PATH}" \
    XDG_CONFIG_HOME=/config \
    XDG_DATA_HOME=/data

ENTRYPOINT ["tivu"]
