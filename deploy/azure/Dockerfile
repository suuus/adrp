# adrp serve for the deploy/azure reference deployment. Same as the repository
# Dockerfile, plus the decision records in deploy/azure/decisions: put the
# meta-spine there (and any reviewed snapshots), then run `azd deploy`.
FROM python:3.12-slim

ENV PYTHONNOUSERSITE=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ADRP_DECISIONS=/decisions

WORKDIR /app
COPY LICENSE ./
COPY src/adrp ./adrp
RUN useradd --uid 10001 --create-home adrp
COPY --chown=adrp deploy/azure/decisions /decisions
RUN rm -f /decisions/README.md

ENV PYTHONPATH=/app
USER adrp
EXPOSE 8088
ENTRYPOINT ["python", "-m", "adrp", "serve", "--host", "0.0.0.0", "--port", "8088"]
