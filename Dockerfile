# Imagen del agente revisor de investigación para publicarlo en la nube (Render, Railway, Cloud Run…).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    AGENTE_EN_LA_NUBE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY agente_revisor/ agente_revisor/
COPY config_ia.json .

# Usuario sin privilegios
RUN useradd --create-home agente && chown -R agente /app
USER agente

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import os,urllib.request;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/salud')" || exit 1

# El puerto lo asigna el servicio en la variable PORT.
CMD ["python", "-m", "agente_revisor", "--web"]
