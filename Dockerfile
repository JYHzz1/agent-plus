FROM python:3.12-slim
WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY workbench ./workbench
RUN useradd --create-home app && mkdir data && chown -R app:app /app
USER app
EXPOSE 8765
CMD [".venv/bin/python", "-m", "uvicorn", "workbench.app:app", "--host", "0.0.0.0", "--port", "8765"]
