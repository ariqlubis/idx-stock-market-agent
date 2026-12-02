FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
RUN useradd --create-home app
COPY --from=build /app/.venv /app/.venv
WORKDIR /home/app
# Public by default, so a server started without any settings never exposes a model key.
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 IDX_AGENT_PUBLIC=true IDX_AGENT_LOG_FORMAT=json
USER app
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn idx_research_agent.web.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
