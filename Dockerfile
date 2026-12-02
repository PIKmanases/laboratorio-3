# API de NovaPedidos. Imagen base fija (versión exacta de Python + Debian) y liviana (slim).
# Dos etapas: la primera instala las dependencias en un venv; la final solo copia el venv y el código.

FROM python:3.12.16-slim-bookworm AS dependencias
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY requirements-api.txt .
RUN pip install -r requirements-api.txt

FROM python:3.12.16-slim-bookworm
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# Usuario sin privilegios
RUN useradd --system --create-home --uid 10001 nova
COPY --from=dependencias /opt/venv /opt/venv
WORKDIR /app
# datos.py busca `datos/` junto a `src/` (parents[2] del módulo): se conserva esa disposición.
COPY --chown=nova:nova src ./src
COPY --chown=nova:nova datos ./datos
USER nova
EXPOSE 8000
# La imagen slim no trae curl: el chequeo usa Python.
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
CMD ["uvicorn", "novapedidos.api:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "8000"]
