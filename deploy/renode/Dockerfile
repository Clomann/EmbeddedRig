# syntax=docker/dockerfile:1.7
# Renode for the simulated bench, plus what its entrypoint needs for simulated
# Ethernet: iproute2 for the TAP device and socat for the port forwards (see
# renode-net). Renode itself still runs as the image's unprivileged user.
FROM antmicro/renode:1.16.1

USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
    iproute2 \
    socat \
    && rm -rf /var/lib/apt/lists/*

COPY --chmod=0755 renode-net /usr/local/bin/renode-net

# The monitor serves one client at a time; a bare connect does not disturb it.
EXPOSE 1234
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=1s --retries=3 \
    CMD ["bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/1234"]
ENTRYPOINT ["/usr/local/bin/renode-net"]
CMD ["renode", "--disable-xwt", "--port", "1234"]
