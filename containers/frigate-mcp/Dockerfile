FROM python:3.15-alpine@sha256:bbd1ee7fbacaa4773bb3043ab007801c98685f4b0098083e75e85b5a155e49cb

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    FRIGATE_SERVER_HOST=0.0.0.0 \
    FRIGATE_SERVER_PORT=8000

COPY pyproject.toml README.md ./
COPY src/ ./src/

RUN pip install --no-cache-dir . \
    && rm -rf /app/src \
    && adduser -D -H -u 10001 app

USER 10001

EXPOSE 8000

# Streamable HTTP transport, endpoint /mcp
CMD ["frigate-mcp-http"]
