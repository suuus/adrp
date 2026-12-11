# ADRP Intent resolution service: Foundry hosted agent (invocations) and MCP over HTTP.
# The image holds no decisions. Mount or bake them at /decisions, or let
# `--pull-every` refresh them from the registered SharePoint sources.
FROM python:3.12-slim

ENV PYTHONNOUSERSITE=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ADRP_DECISIONS=/decisions

WORKDIR /app
# ADRP uses only the standard library, so the image needs no package index
# and builds without network access.
COPY LICENSE ./
COPY src/adrp ./adrp
RUN useradd --uid 10001 --create-home adrp && mkdir -p /decisions && chown adrp /decisions

ENV PYTHONPATH=/app
USER adrp
EXPOSE 8088
ENTRYPOINT ["python", "-m", "adrp", "serve", "--host", "0.0.0.0", "--port", "8088"]
