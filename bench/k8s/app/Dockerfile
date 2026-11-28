# syntax=docker/dockerfile:1
# Build from the repository root, so that kirimi is built from the working tree:
#     docker build -f bench/k8s/app/Dockerfile -t kirimi-bench-app:dev .

# The extension is not abi3, so it is built for the runtime's Python (3.13).
FROM rust:1-slim-trixie AS wheel
COPY --from=astral/uv:0.13.9 /uv /usr/local/bin/uv
WORKDIR /src
COPY Cargo.toml Cargo.lock pyproject.toml README.md LICENSE ./
COPY crates crates
COPY python python
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/root/.cache/uv \
    --mount=type=cache,target=/src/target \
    uv build --wheel --python 3.13 --out-dir /dist

FROM python:3.13.18-slim-trixie
COPY bench/k8s/app/requirements.txt /tmp/requirements.txt
RUN --mount=type=bind,from=wheel,source=/dist,target=/dist \
    pip install --no-cache-dir --root-user-action=ignore -r /tmp/requirements.txt /dist/*.whl
WORKDIR /app
COPY bench/k8s/app/main.py bench/k8s/app/common.py bench/k8s/app/kirimi_starlette.py bench/k8s/app/streaming.py ./
USER 1000
EXPOSE 8000
# One process per pod; Kubernetes scales replicas. No access log, as in most
# production setups that log at the ingress instead.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--loop", "uvloop", "--http", "httptools", "--no-access-log"]
