# Agente revisor de proyectos de investigación

Agente de IA hecho desde cero que revisa proyectos de investigación de Ingeniería de Sistemas
(.docx o .pdf) contra la rúbrica del docente y devuelve qué falencias tienen y qué corregir.

No usa ningún chatbot ni plantilla existente: el flujo, las reglas, las herramientas del agente y los
informes están programados aquí. La única parte externa es el modelo de Claude, que se llama por HTTP.

## Cómo funciona

```
documento (.docx/.pdf)
   │
   ▼  extractor.py      separa el texto por apartado, tablas y títulos de tablas/figuras
   ▼  reglas.py         revisiones exactas en código (sin IA)
   ▼  referencias.py    citas vs lista, antigüedad, APA 7 básico, DOI en Crossref
   ▼  ia.py             agente con herramientas: lee secciones, tablas y busca texto,
   │                    y entrega el informe estructurado (coherencia, metodología, Scrum…)
   ▼  informe.py        Markdown, HTML o Word
```

Qué revisa **el código** (siempre, sin clave de API):
- Presencia de cada apartado de la rúbrica y palabras por apartado contra su rango (texto y tablas por separado).
- Elementos esperados por apartado (por palabras clave: síntomas, causas, beneficiarios, roles de Scrum…).
- Título (longitud), objetivos (verbo en infinitivo y verbo verificable) y su relación con las preguntas.
- Matriz de operacionalización (columnas y celdas vacías) y variables que no aparecen en ella.
- Citas del texto contra la lista de referencias (en ambos sentidos), antigüedad de las fuentes,
  orden alfabético, «s. f.», «et al.» en la lista, artículos sin DOI, y existencia del DOI en Crossref.
- Tablas y figuras: numeración consecutiva y que todas se mencionen en el texto.
- Contradicciones básicas: muestreo por conveniencia llamado probabilístico.

Qué revisa **la IA** (necesita clave): coherencia título → problema → pregunta → objetivos → variables →
indicadores → instrumentos, calidad del planteamiento y de la metodología, Scrum, integridad
(resultados o avances no sustentados) y afirmaciones sin cita.

## Publicar en la nube

Ver [DESPLIEGUE.md](DESPLIEGUE.md): Docker, Render (con `render.yaml`) o Google Cloud Run, con contraseña de
acceso, límite de revisiones por hora y aviso de privacidad.

## Instalación

```bash
pip install -r requirements.txt
```
Necesita Python 3.10 o superior.

## Uso como programa

- **`AgenteRevisor.exe`** (carpeta `programa/`): doble clic. Abre la interfaz en el navegador; no necesita Python.
  Deja la ventana negra abierta mientras lo usas. Junto al `.exe` va `config_ia.json`.
- En la página: arrastra el proyecto, pulsa **Revisar proyecto** y, en el informe, usa **Descargar en Word**,
  **Imprimir / guardar PDF** o **Revisar otro proyecto**.
- **`Agente revisor.bat`**: lo mismo, desde el código fuente (necesita Python y `pip install -r requirements.txt`).
- Para volver a generar el `.exe`: ver «Empaquetar» más abajo.

## Uso por línea de comandos

```bash
python -m agente_revisor mi_proyecto.docx --sin-ia          # solo revisiones automáticas
python -m agente_revisor mi_proyecto.docx --formatos md,docx,html
python -m agente_revisor --web                               # interfaz en http://127.0.0.1:8000
```

## Cronograma del proyecto

Si el proyecto incluye un cronograma (una tabla con actividades y semanas, como «Tabla 5. Cronograma de actividades»),
el agente lo revisa **dentro del mismo documento** y agrega al informe una **explicación breve** (sección 9).
Si el proyecto no trae cronograma, el informe no dice nada al respecto. Esta revisión **no cambia** la valoración de
la rúbrica.

- Comprobaciones en código: inicio ≤ fin, duraciones, dependencias, número y duración de sprints, semanas totales,
  requisitos RF y meta de respuestas frente al resto del documento, sobrecarga semanal y actividades que el documento
  no menciona (estas dos últimas solo como «Verificar»).
- Con IA: coherencia con la metodología y realismo de las duraciones; nunca es crítico ni se atribuye a la rúbrica.
- Opcional, por línea de comandos: `--cronograma archivo.xlsx` revisa también un cronograma en Excel.

## Motores de IA (`config_ia.json`)

La interfaz no tiene selector de IA: el motor se fija en `config_ia.json`. El agente prueba los motores en el
orden de `"orden"` y, si uno falla (sin cupo, sin conexión, no instalado), pasa al siguiente. Qué motor respondió
queda en `agente.log`, junto al programa.

| Motor | Qué usa | Requisito |
|---|---|---|
| `claude-cli` | Cuenta de claude.ai | Claude Code instalado y con sesión iniciada |
| `codex-cli` | Cuenta de ChatGPT | Codex CLI instalado y con sesión (`codex login`) |
| `antigravity-cli` | Cuenta de Google | Antigravity (`agy`) instalado y con sesión iniciada |
| `gemini-cli` | Gemini CLI con su clave | `gemini` configurado con «Use Gemini API Key» |
| `anthropic` | API de Claude | Clave `ANTHROPIC_API_KEY` |
| `openai` | API de OpenAI (ChatGPT) | Clave `OPENAI_API_KEY` |
| `gemini` | API de Google Gemini | Clave `GEMINI_API_KEY` (gratis en aistudio.google.com) |
| `deepseek` | API de DeepSeek | Clave `DEEPSEEK_API_KEY` (platform.deepseek.com) |
| `ollama` | Modelo local, gratis y sin internet | Ollama abierto y el modelo descargado (`ollama pull qwen3:4b`) |

**Dónde poner las claves:** en `config_ia.local.json` (copia `config_ia.local.ejemplo.json`), junto a
`config_ia.json` o junto al `.exe`, o como variables de entorno. Ese archivo está en `.gitignore`: nunca se sube.
No pongas claves en `config_ia.json`.

**Ollama (local):** está configurado (API propia con 32 768 tokens de contexto, temperatura 0, sin «modo
pensamiento», modelo `qwen3:4b`) pero **no está en el orden automático**: en un portátil con una RTX 3050 de 4 GB se
midió 1,6 tokens por segundo, y una revisión completa tardaría más de 30 minutos. Para usarlo en un PC con más memoria
de video, agrega `"ollama"` al final de `"orden"` en `config_ia.json` (o usa `--proveedor ollama`).

- Con las claves de API el modelo trabaja como agente con herramientas (`leer_seccion`, `leer_tabla`,
  `buscar_en_documento`, `listar_referencias`, `entregar_informe`).
- Con las cuentas (CLI) el documento va completo en un mensaje y la respuesta se pide con un esquema JSON.
- Los modelos de cada motor se cambian en `"modelos"`. No subas `config_ia.json` con claves a ningún repositorio.

## Cambiar la rúbrica

Cada apartado tiene en `patron` los nombres con que se reconoce (por ejemplo «Antecedentes» para el estado
del arte, «Diseño metodológico» para la metodología o «Bibliografía» para las referencias). Los títulos se
reconocen con estilo de título de Word, en negrita o mayúsculas, con numeración arábiga o romana, y se ignora
la tabla de contenido. Si no se reconoce ningún apartado, se revisa el texto completo y se avisa.

Los apartados, rangos de palabras, elementos esperados y columnas de la matriz están en
`agente_revisor/rubrica.json`. Se edita sin tocar el código. El criterio del agente de IA está en
`agente_revisor/prompt_sistema.md`, y los temas vistos en clase (enfoques, alcances, muestreo, operacionalización,
validez, ética, Scrum…) en `agente_revisor/temas_clase.md`. Ese archivo se puede reemplazar por la lista exacta del docente.

## Empaquetar el .exe

```bash
pip install pyinstaller
pyinstaller --onefile --console --name AgenteRevisor --distpath ../programa ^
  --add-data "agente_revisor/rubrica.json;agente_revisor" --add-data "agente_revisor/prompt_sistema.md;agente_revisor" --add-data "agente_revisor/rubrica_criterios.md;agente_revisor" ^
  --add-data "agente_revisor/temas_clase.md;agente_revisor" --collect-submodules pdfplumber --collect-data docx iniciar_agente.py
```
Después copia `config_ia.json` junto al `.exe`.

## Pruebas

```bash
python -m pytest -q
```
Las pruebas cubren el extractor (.docx y .pdf), cada regla con un documento deliberadamente malo,
las referencias, la verificación de DOI, el bucle de la IA con una API simulada, los informes y la interfaz web.

## Límites que conviene conocer

- Las revisiones por palabras clave son heurísticas: pueden fallar. El informe lo indica y hay que confirmarlas leyendo el texto.
- En PDF el conteo de palabras incluye el texto de las tablas y las tablas se detectan de forma aproximada. Para mayor exactitud, revisa el .docx.
- La verificación de DOI usa Crossref. Si un DOI es de otra agencia (por ejemplo DataCite) puede salir «no encontrado» aunque exista. Sin internet queda «no verificado».
- El agente no reemplaza al docente: da una guía, no una calificación. No evalúa si las fuentes existen más allá del DOI.
- Cada revisión con IA consume tokens de la API (tiene costo).
- Solo se envía a la API el texto que el modelo lee con sus herramientas. No subas trabajos de otras personas sin su permiso.
