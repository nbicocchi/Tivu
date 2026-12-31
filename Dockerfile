FROM python:3.13-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg intel-media-va-driver mesa-va-drivers openssl tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src/tivu/ src/tivu/
RUN pip install --no-cache-dir --root-user-action=ignore --disable-pip-version-check .

ENV XDG_DATA_HOME=/data
ENTRYPOINT ["tivu"]
