# The image of the team server: the engine and the gateway. Owner: dev209.
#
#   docker build -f server/Dockerfile -t nx-server .
#
# Behind a proxy that signs its own certificates, add --secret id=ca,src=<file.pem>. Where outside registries
# are not allowed, name your copies with --build-arg PYTHON_IMAGE=... and UV_IMAGE=...
# See docs/decisions/E02.1.md.

ARG PYTHON_IMAGE=docker.io/library/python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ARG UV_IMAGE=ghcr.io/astral-sh/uv@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/app UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /source
COPY . .
RUN --mount=type=secret,id=ca,target=/run/ca.pem --mount=type=cache,target=/root/.cache/uv \
    if [ -s /run/ca.pem ]; then export SSL_CERT_FILE=/run/ca.pem; fi \
    && uv sync --frozen --no-dev --no-editable --package nx-engine --extra server
# Our training code runs in the Python of a training pack or on a GPU server. It has to be of the same version as the
# engine, so the engine carries it and gives each run a copy. The second line fails when the engine does not find it.
RUN cp -r workers /app/lib/python3.12/site-packages/nx_engine/workers \
    && /app/bin/python -I -c "from nx_engine.contracts.compute import PackKind; from nx_engine.modules.compute.runs.code import worker_code; worker_code(PackKind.TRAINER)"
# The list of everything in this image with its licences, for "About".
RUN PYTHONPATH=/source/engine:/source/tools /app/bin/python -m nx_engine.modules.security.supply licences --server \
    /app/lib/python3.12/site-packages

FROM ${PYTHON_IMAGE}
# The model server of the add-on pack (llama.cpp) needs this library of GCC, and the image of Python leaves it out.
RUN if ! ldconfig -p | grep -q libgomp.so.1; then \
    apt-get update && apt-get install --yes --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*; fi
COPY --from=build /app /app
RUN useradd --uid 10001 --user-group --no-create-home --home-dir /data nx && install -d -o nx -g nx /data
ENV PATH=/app/bin:$PATH HOME=/data PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
WORKDIR /data
EXPOSE 8000
# -I: nothing in the current folder is ever imported.
ENTRYPOINT ["python", "-I", "-m", "nx_engine", "--mode", "server"]
