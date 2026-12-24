# syntax=docker/dockerfile:1
# One image for linux/arm64 (DGX Spark) and linux/amd64, two roles:
#   docanon-service   API and workspace   (default)
#   docanon-parser    reads untrusted files, on a network with no way out
# Nothing is downloaded when it runs.
ARG BASE=python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7

FROM ${BASE} AS build
WORKDIR /src
COPY requirements/service.lock pyproject.toml README.md ./
COPY docanon ./docanon
# The optional secret "ca" is for networks whose proxy has its own certificate.
RUN --mount=type=secret,id=ca,target=/run/ca.pem,mode=0444 \
    if [ -s /run/ca.pem ]; then export PIP_CERT=/run/ca.pem; fi; \
    python -m venv /opt/docanon \
 && /opt/docanon/bin/pip install --no-cache-dir --require-hashes --only-binary=:all: -r service.lock \
 && pip install --no-cache-dir --target /tmp/b "setuptools==80.9.0" \
 && PYTHONPATH=/tmp/b /opt/docanon/bin/pip install --no-cache-dir --no-deps --no-build-isolation . \
 && rm -rf /opt/docanon/bin/pip* /opt/docanon/lib/python*/site-packages/pip*

FROM ${BASE}
RUN --mount=type=secret,id=ca,target=/run/ca.pem,mode=0444 \
    sed -i 's#http://#https://#' /etc/apt/sources.list.d/debian.sources; \
    if [ -s /run/ca.pem ]; then echo 'Acquire::https::CAInfo "/run/ca.pem";' > /etc/apt/apt.conf.d/99ca; fi; \
    apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui \
      tesseract-ocr tesseract-ocr-eng tesseract-ocr-spa fonts-dejavu-core fonts-liberation2 util-linux \
 && rm -rf /var/lib/apt/lists/* /etc/apt/apt.conf.d/99ca \
 && useradd --uid 10001 --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin docanon \
 && install -d -o 10001 -g 10001 -m 0700 /data
COPY --from=build /opt/docanon /opt/docanon
ENV PATH=/opt/docanon/bin:/usr/local/bin:/usr/bin:/bin PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp DOCANON_DATA_DIR=/data
USER 10001:10001
EXPOSE 8080 8090
CMD ["docanon-service"]
