# syntax=docker/dockerfile:1
FROM python:3.13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Run as uid 1000: the audio directory is normally a bind mount owned by the host
# user, and root-owned segment files are a nuisance to clean up afterwards.
RUN useradd --uid 1000 --create-home app

WORKDIR /app
COPY chapter_stream ./chapter_stream
COPY static ./static

ENV PYTHONUNBUFFERED=1 \
    PORT=8080 \
    DATA_DIR=/data \
    KNOWLEDGE_DIR=/knowledge

RUN mkdir -p /data && chown app /data
USER app

EXPOSE 8080
CMD ["python", "-m", "chapter_stream"]
