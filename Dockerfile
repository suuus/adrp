# ADRP Intent resolution service: Foundry hosted agent (invocations) and MCP over HTTP.
# The image holds no decisions. Mount or bake them at /decisions, or let
# `--pull-every` refresh them from the registered SharePoint sources.
FROM python:3.12-slim

ENV PYTHONNOUSERSITE=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ADRP_DECISIONS=/decisions

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY schemas ./schemas
RUN pip install --no-cache-dir . && useradd --uid 10001 --create-home adrp && mkdir -p /decisions && chown adrp /decisions

USER adrp
EXPOSE 8088
ENTRYPOINT ["adrp", "serve", "--host", "0.0.0.0", "--port", "8088"]
