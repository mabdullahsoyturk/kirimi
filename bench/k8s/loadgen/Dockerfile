# syntax=docker/dockerfile:1
#     docker build -t kirimi-bench-loadgen:dev bench/k8s/loadgen
FROM python:3.13.18-slim-trixie AS bodies
COPY make_bodies.py /make_bodies.py
RUN python /make_bodies.py /bodies

FROM grafana/k6:1.4.2
# tc, for the per-connection upload rate limit (set by an init container).
USER root
RUN apk add --no-cache iproute2-tc
USER k6
COPY --from=bodies /bodies /bodies
COPY script.js /script.js
