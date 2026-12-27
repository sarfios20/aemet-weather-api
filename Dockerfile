FROM python:3.13-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.11.2 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY src/ src/
RUN uv sync --locked --no-dev --no-editable --no-cache

USER 10001
ENV PATH="/app/.venv/bin:$PATH"
CMD ["python", "-m", "weather.api"]
