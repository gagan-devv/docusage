# syntax=docker/dockerfile:1.4

# Stage 1: Fast virtual environment build using uv and BuildKit cache
FROM python:3.12-slim AS builder

WORKDIR /app

# Copy official standalone uv binary
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

# Create isolated virtual environment
RUN uv venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .

# Install dependencies into /opt/venv with host-persisted uv cache mount (CPU-only torch)
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy \
    UV_EXTRA_INDEX_URL=https://download.pytorch.org/whl/cpu \
    UV_INDEX_STRATEGY=unsafe-best-match \
    uv pip install -r requirements.txt

# Stage 2: Minimal runtime image
FROM python:3.12-slim AS runner

WORKDIR /app

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Copy virtual environment from builder
COPY --from=builder /opt/venv /opt/venv

# Create non-root user and copy application source
RUN groupadd --system appuser && useradd --system --gid appuser --create-home appuser \
    && mkdir -p /app/data/contracts /home/appuser/.cache/huggingface /home/appuser/.cache/torch \
    && chown -R appuser:appuser /app/data /home/appuser/.cache
COPY --chown=appuser:appuser . .

USER appuser

EXPOSE 8000

CMD ["uvicorn", "src.backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]