# Publicar el agente en la nube

El agente es una aplicación web (Python, sin dependencias de servidor externas). Se publica como **contenedor Docker**.
Este repositorio ya trae todo lo necesario: `Dockerfile`, `render.yaml`, la ruta de salud `/salud`, contraseña de
acceso, límite de revisiones por hora y aviso de privacidad.

## Lo importante antes de empezar

- **En la nube no están tus cuentas de Claude/ChatGPT del PC.** Allá la IA funciona con **una clave de API**
  (basta una): `ANTHROPIC_API_KEY` (Claude), `OPENAI_API_KEY` (ChatGPT), `GEMINI_API_KEY` (Google AI Studio) o `DEEPSEEK_API_KEY` (DeepSeek).
  Se paga por uso; cada revisión completa (documento + segunda revisión + cronograma) hace 3 a 4 llamadas.
  Sin ninguna clave, el agente funciona igual pero solo con las revisiones automáticas.
- **Nunca pongas las claves en el código ni en `config_ia.json`.** Van como variables de entorno («secretos») del servicio.
- **Pon una contraseña** (`AGENTE_CLAVE_ACCESO`) para que solo tu curso use el agente y nadie gaste tus claves.

## Variables de entorno

| Variable | Para qué | Ejemplo |
|---|---|---|
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `GEMINI_API_KEY` / `DEEPSEEK_API_KEY` | Clave de IA (una basta) | `sk-ant-…` |
| `AGENTE_CLAVE_ACCESO` | Contraseña para entrar a la página (el navegador la pide; el usuario puede ser cualquiera) | `curso2026` |
| `AGENTE_LIMITE_POR_HORA` | Máximo de revisiones por persona y hora (0 = sin límite) | `10` |
| `AGENTE_EN_LA_NUBE` | Muestra el aviso de privacidad | `1` (ya viene en el Dockerfile) |
| `PORT` | Puerto; lo pone el servicio automáticamente | — |

## Opción A: Render (la más sencilla, tiene plan gratis)

1. Entra a https://render.com e inicia sesión con tu cuenta de GitHub.
2. **New + → Blueprint** y elige este repositorio. Render lee `render.yaml`.
3. Te pedirá los valores secretos: escribe tu `AGENTE_CLAVE_ACCESO` y **una** clave de IA (deja vacías las otras).
4. **Apply**. En unos minutos tendrás una dirección como `https://agente-revisor-investigacion.onrender.com`.
5. Ábrela, escribe la contraseña (usuario: cualquiera) y sube un proyecto.

Notas del plan gratis: el servicio «se duerme» tras un rato sin uso y la primera visita tarda ~1 minuto en despertar.
Si usas Claude por API, en `config_ia.json` el modelo de `anthropic` es `claude-sonnet-5-5`.

## Opción B: Google Cloud Run

```bash
gcloud run deploy agente-revisor --source . --region us-central1 --allow-unauthenticated \
  --set-env-vars AGENTE_LIMITE_POR_HORA=10 \
  --set-secrets ANTHROPIC_API_KEY=anthropic-key:latest,AGENTE_CLAVE_ACCESO=clave-acceso:latest \
  --timeout 600
```
(Antes crea los secretos en Secret Manager. `--timeout 600` da tiempo a la revisión con IA.)

## Probar el contenedor en tu PC

```bash
docker build -t agente-revisor .
docker run -p 8080:8000 -e AGENTE_CLAVE_ACCESO=prueba -e ANTHROPIC_API_KEY=tu_clave agente-revisor
```
Luego abre http://127.0.0.1:8080 (usuario: cualquiera, contraseña: `prueba`).

## Privacidad

El texto de los documentos se envía al proveedor de IA elegido para el análisis. Los archivos no se guardan en el
servidor: se procesan en una carpeta temporal y se borran; los informes quedan en memoria solo para descargarlos y
desaparecen al reiniciar. La página lo advierte y pide no subir trabajos de otras personas sin su permiso.
