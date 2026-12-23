# Image for the scheduled jobs and for the MCP server. The deployed MCP service
# overrides the command with `treino mcp --http`, on an internal port for the
# gateway only. The image publishes no port, and its default command only keeps
# the container alive for the jobs.
FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONIOENCODING=utf-8 \
    TREINO_ROOT=/app

WORKDIR /app

# Non-editable install with the MCP extra so `treino` and the MCP SDK are on
# PATH. Root wrappers stay in the image so `python job.py sync|relatorio`
# (which still subprocesses sync.py / report.py / …) keep working.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[mcp]"

COPY . .
RUN useradd --uid 10001 --no-create-home treino \
    && mkdir -p data/raw reports \
    && chown -R treino /app/data /app/reports
USER treino

# Healthy = Python, psycopg and MCP load. Does not touch the database on
# purpose: a Postgres outage must not mark this container unhealthy.
HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
    CMD python -c "import psycopg, mcp, db, hevy, strava_client" || exit 1

# Idle loop for Scheduled Tasks / docker exec. No ENTRYPOINT so
# `docker exec … treino mcp` and `python job.py …` stay unchanged.
CMD ["sh", "-c", "trap 'exit 0' TERM INT; while :; do sleep 3600 & wait $!; done"]
