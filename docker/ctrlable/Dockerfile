# Ctrlable build: upstream's release image with our patched Python source on
# top. Only frigate/ differs from upstream on this branch, so the web UI,
# ffmpeg, go2rtc and detector runtimes are upstream's own.
ARG BASE=ghcr.io/blakeblackshear/frigate:0.18.0
FROM ${BASE}
ARG VERSION
COPY frigate/ /opt/frigate/frigate/
RUN test -n "${VERSION}" \
    && echo "VERSION = \"${VERSION}\"" > /opt/frigate/frigate/version.py \
    && python3 -m compileall -q /opt/frigate/frigate
LABEL org.opencontainers.image.source="https://github.com/Ctrlable/frigate" \
      org.opencontainers.image.version="${VERSION}"
