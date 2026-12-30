# The Ookla Speedtest CLI, checked against known hashes.
FROM python:3.14-slim AS speedtest
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates
RUN set -eu; \
    arch="$(uname -m)"; \
    case "$arch" in \
      x86_64)  sha=5690596c54ff9bed63fa3732f818a05dbc2db19ad36ed68f21ca5f64d5cfeeb7 ;; \
      aarch64) sha=3953d231da3783e2bf8904b6dd72767c5c6e533e163d3742fd0437affa431bd3 ;; \
      *) echo "No Speedtest CLI for $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/speedtest.tgz "https://install.speedtest.net/app/cli/ookla-speedtest-1.2.0-linux-$arch.tgz"; \
    echo "$sha  /tmp/speedtest.tgz" | sha256sum -c -; \
    tar -xzf /tmp/speedtest.tgz -C /usr/local/bin speedtest

FROM python:3.14-slim
COPY --from=speedtest /usr/local/bin/speedtest /usr/local/bin/speedtest
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY *.py dashboard.html /app/

# The program can't change its own files here: updates come from a new image.
# Settings, history, and logs go to the current folder, which is the volume.
RUN useradd --create-home monitor && install -d -o monitor -g monitor /data
USER monitor
WORKDIR /data
VOLUME /data

# Inside a container, the dashboard must listen on every address to be
# reachable. It only does so when WEB_PASSWORD is set.
ENV WEB_HOST=0.0.0.0 PYTHONUNBUFFERED=1
EXPOSE 8765
CMD ["python", "/app/connection_monitor.py"]
