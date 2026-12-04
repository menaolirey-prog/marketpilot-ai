# API FastAPI. Imagen base fijada por digest (python:3.12-slim).
# Paquete React/CSS de las plantillas de piezas (mismo digest de Node que frontend/Dockerfile).
FROM node@sha256:e9f565d32859f0cbfb52125eafe8be39390f24dac302dc3cdf566e8ba3ab21ee AS creative
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-fund
COPY frontend/vite.creative.config.ts ./
COPY frontend/src/creative ./src/creative
RUN npm run build:creative

FROM python@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS builder
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install --no-cache-dir uv==0.13.9
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY --from=creative /app/src/marketpilot/creative/web ./src/marketpilot/creative/web
# Solo dependencias de ejecución, exactamente las del lockfile.
RUN uv sync --locked --no-dev --no-editable

FROM python@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright HOME=/tmp
# FFmpeg local (paquete de Debian) para renderizar reels; sin servicios externos.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 10001 app && useradd --system --uid 10001 --gid app --no-create-home app
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
# Voz en off local: intérprete SEPARADO (Piper, GPL-3.0, proceso aparte) y tres voces con licencia
# comercial leída de sus fichas oficiales. Los modelos se verifican por checksum. Sin servicios externos.
COPY docker/install_voices.py /tmp/install_voices.py
RUN python -m venv /opt/voice && /opt/voice/bin/pip install --no-cache-dir piper-tts==1.8.0 kokoro-onnx==0.6.1  && mkdir -p /opt/voice/models && python /tmp/install_voices.py && rm /tmp/install_voices.py
# Chromium sin interfaz para exportar las plantillas a PNG (descarga gratuita, solo al construir).
RUN playwright install --with-deps --only-shell chromium && rm -rf /var/lib/apt/lists/*
COPY alembic.ini ./
COPY migrations ./migrations
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"]
CMD ["uvicorn", "marketpilot.main:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8000"]
