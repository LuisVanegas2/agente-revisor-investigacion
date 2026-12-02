"""Motores de IA que puede usar el agente.

La configuración vive en `config_ia.json` (junto al programa o en la raíz del proyecto) y la interfaz no la
muestra: el agente prueba los motores en el orden configurado y, si uno falla, pasa al siguiente.

Cuentas iniciadas en este PC (sin clave):
- claude-cli : Claude Code con la cuenta de claude.ai (`claude -p`).
- codex-cli  : Codex con la cuenta de ChatGPT (`codex exec`).
- antigravity-cli: Antigravity con la cuenta de Google (`agy`). Google ya no permite cuentas personales en Gemini CLI.
- gemini-cli : Gemini CLI (hoy solo sirve con clave o cuenta de empresa).
Claves de API:
- anthropic  : ANTHROPIC_API_KEY
- openai     : OPENAI_API_KEY
- gemini     : GEMINI_API_KEY (gratis en aistudio.google.com)
Local:
- ollama     : modelo descargado con Ollama.

Con claves de API el modelo trabaja como agente con herramientas. Con las cuentas (CLI) el documento va
completo en un solo mensaje y la respuesta se pide con un esquema JSON.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
GEMINI_ESPERA = 180  # segundos máximos por respuesta antes de probar el siguiente modelo
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"

CUENTAS = ("claude-cli", "codex-cli", "antigravity-cli", "gemini-cli")
APIS = ("anthropic", "openai", "gemini", "deepseek", "ollama")
PROVEEDORES = CUENTAS + APIS
EJECUTABLE = {"claude-cli": "claude", "codex-cli": "codex", "antigravity-cli": "agy", "gemini-cli": "gemini"}
VARIABLE_CLAVE = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY",
                  "deepseek": "DEEPSEEK_API_KEY"}

CONFIG_POR_DEFECTO = {
    "orden": ["claude-cli", "codex-cli", "antigravity-cli", "gemini-cli", "anthropic", "openai", "gemini", "deepseek"],
    "claves": {"anthropic": "", "openai": "", "gemini": "", "deepseek": ""},
    "modelos": {"claude-cli": "sonnet", "codex-cli": "", "antigravity-cli": "", "gemini-cli": "gemini-3-flash-preview",
                "anthropic": "claude-sonnet-5-5", "openai": "gpt-4.1", "gemini": "gemini-3.8-flash",
                "deepseek": "deepseek-chat", "ollama": "qwen3:4b"},
    # Si un modelo se queda sin cuota (429) o no existe (404), se prueban estos en orden.
    "modelos_respaldo": {"gemini": ["gemini-3.8-flash", "gemini-3.5-flash", "gemini-3-flash-preview",
                                    "gemini-flash-lite-latest"]},
    # Motores que reciben el documento completo en un solo mensaje (menos llamadas: útil con cuotas gratuitas).
    "un_solo_mensaje": ["gemini", "deepseek", "ollama"],
    # Modelo rápido para tareas simples (cronograma y segunda revisión); la revisión principal usa el normal.
    "modelos_rapidos": {"gemini": "gemini-flash-lite-latest"},
    "ollama_url": "http://127.0.0.1:11434",
    "ollama_contexto": 32768,   # tokens de contexto para Ollama (los proyectos son largos)
    "auditoria": True,
    "tiempo_max_segundos": 900,
}

log = logging.getLogger("agente_revisor")


class ErrorAPI(Exception):
    pass


# ------------------------------------------------------------ configuración
def carpeta_usuario() -> Path:
    """Carpeta del programa: junto al .exe si está empaquetado; si no, la raíz del proyecto."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def cargar_config(ruta: str | os.PathLike | None = None) -> dict:
    """config_ia.json y, encima, config_ia.local.json (para claves; ese archivo no se sube a GitHub)."""
    cfg = copy.deepcopy(CONFIG_POR_DEFECTO)
    ruta = Path(ruta) if ruta else carpeta_usuario() / "config_ia.json"
    for archivo in (ruta, ruta.with_name("config_ia.local.json")):
        if not archivo.exists():
            continue
        try:
            datos = json.loads(archivo.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            log.warning("%s no se pudo leer (%s); se ignora", archivo.name, e)
            continue
        for k, v in datos.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            elif not k.startswith("_"):
                cfg[k] = v
    if str(cfg.get("ollama_url", "")).endswith("/v1/chat/completions"):  # configuración antigua
        cfg["ollama_url"] = cfg["ollama_url"][: -len("/v1/chat/completions")]
    return cfg


def clave(proveedor: str, cfg: dict) -> str | None:
    var = VARIABLE_CLAVE.get(proveedor)
    if not var:
        return None
    return (os.environ.get(var) or (os.environ.get("GOOGLE_API_KEY") if proveedor == "gemini" else None)
            or cfg.get("claves", {}).get(proveedor) or None)


def disponible(proveedor: str, cfg: dict) -> bool:
    if proveedor in CUENTAS:
        return shutil.which(EJECUTABLE[proveedor]) is not None
    if proveedor == "ollama":
        return ollama_activo(cfg)
    return bool(clave(proveedor, cfg))


def ollama_activo(cfg: dict) -> bool:
    """Ollama cuenta como disponible solo si su servidor responde (así no se espera en vano)."""
    url = (os.environ.get("OLLAMA_URL") or cfg.get("ollama_url") or "").rstrip("/")
    if not url:
        return False
    previo = _ollama_cache.get(url)
    if previo and time.time() - previo[0] < 15:
        return previo[1]
    try:
        with urllib.request.urlopen(url + "/api/tags", timeout=1.5) as r:
            activo = r.status == 200
    except Exception:
        activo = False
    _ollama_cache[url] = (time.time(), activo)
    return activo


_ollama_cache: dict[str, tuple[float, bool]] = {}


def candidatos(cfg: dict | None = None) -> list[str]:
    cfg = cfg or cargar_config()
    return [p for p in cfg.get("orden", []) if p in PROVEEDORES and disponible(p, cfg)]


def detectar() -> str | None:
    c = candidatos()
    return c[0] if c else None


# ------------------------------------------------------------ HTTP
def _post(url: str, cuerpo: dict, headers: dict, timeout: int = 300, reintentos: int = 2) -> dict:
    datos = json.dumps(cuerpo).encode("utf-8")
    req = urllib.request.Request(url, data=datos, method="POST", headers={"content-type": "application/json", **headers})
    for intento in range(reintentos + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            detalle = e.read().decode("utf-8", "ignore")[:300]
            # Cuota diaria agotada: reintentar no sirve, se pasa enseguida al modelo de respaldo.
            sin_cuota = e.code == 429 and re.search(r"quota|RESOURCE_EXHAUSTED", detalle, re.I)
            if e.code in (429, 500, 503, 529) and intento < reintentos and not sin_cuota:
                time.sleep(3 * (intento + 1)); continue
            raise ErrorAPI(f"La API respondió {e.code}: {detalle}") from e
        except urllib.error.URLError as e:
            raise ErrorAPI(f"No se pudo conectar con {url}: {e.reason}") from e
        except TimeoutError as e:  # el motor tardó más del límite: se pasa al siguiente motor
            raise ErrorAPI(f"{url} tardó más de {timeout} s en responder.") from e
        except (OSError, ValueError) as e:  # conexión cortada o respuesta que no es JSON
            raise ErrorAPI(f"Error de comunicación con {url}: {type(e).__name__}") from e
    raise ErrorAPI("Se agotaron los reintentos")


def a_openai(cuerpo: dict, campo_tokens: str = "max_tokens") -> dict:
    """Convierte un cuerpo de la API de Claude (mensajes y herramientas) al formato OpenAI."""
    msgs = [{"role": "system", "content": cuerpo.get("system", "")}]
    for m in cuerpo["messages"]:
        c = m["content"]
        if isinstance(c, str):
            msgs.append({"role": m["role"], "content": c}); continue
        if m["role"] == "assistant":
            texto = "".join(b.get("text", "") for b in c if b.get("type") == "text")
            llamadas = []
            for b in c:
                if b.get("type") != "tool_use":
                    continue
                llamada = {"id": b["id"], "type": "function",
                           "function": {"name": b["name"], "arguments": json.dumps(b.get("input", {}), ensure_ascii=False)}}
                if b.get("extra_content"):  # Gemini 3: la «firma de pensamiento» debe volver tal cual
                    llamada["extra_content"] = b["extra_content"]
                llamadas.append(llamada)
            msg = {"role": "assistant", "content": texto or None}
            if llamadas:
                msg["tool_calls"] = llamadas
            msgs.append(msg)
        else:
            for b in c:
                if b.get("type") == "tool_result":
                    msgs.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": str(b.get("content", ""))})
                elif b.get("type") == "text":
                    msgs.append({"role": "user", "content": b["text"]})
    herramientas = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                      "parameters": t["input_schema"]}} for t in cuerpo.get("tools", [])]
    salida = {"model": cuerpo["model"], "messages": msgs, "tools": herramientas,
              campo_tokens: cuerpo.get("max_tokens", 6000)}
    if "temperature" in cuerpo:
        salida["temperature"] = cuerpo["temperature"]
    if isinstance(cuerpo.get("tool_choice"), dict) and cuerpo["tool_choice"].get("name"):
        salida["tool_choice"] = {"type": "function", "function": {"name": cuerpo["tool_choice"]["name"]}}
    return salida


def de_openai(resp: dict) -> dict:
    """Convierte la respuesta OpenAI a bloques de contenido al estilo de Claude."""
    try:
        msg = resp["message"] if "message" in resp and "choices" not in resp else resp["choices"][0]["message"]  # Ollama nativo
    except (KeyError, IndexError, TypeError) as e:
        raise ErrorAPI(f"Respuesta inesperada del modelo: {str(resp)[:300]}") from e
    bloques = []
    if msg.get("content"):
        bloques.append({"type": "text", "text": msg["content"]})
    for i, tc in enumerate(msg.get("tool_calls") or []):
        args = tc.get("function", {}).get("arguments") or "{}"
        try:
            entrada = json.loads(args) if isinstance(args, str) else args
        except json.JSONDecodeError:
            entrada = {}
        bloque = {"type": "tool_use", "id": tc.get("id") or f"llamada_{i}", "name": tc["function"]["name"],
                  "input": entrada}
        if tc.get("extra_content"):  # se conserva para devolverlo en la siguiente vuelta (Gemini 3)
            bloque["extra_content"] = tc["extra_content"]
        bloques.append(bloque)
    return {"content": bloques}


def transporte(proveedor: str, cfg: dict | None = None, api_key: str | None = None):
    """Devuelve transporte(cuerpo_claude) -> respuesta_claude para el bucle del agente."""
    cfg = cfg or cargar_config()
    k = api_key or clave(proveedor, cfg)
    if proveedor == "anthropic":
        if not k:
            raise ErrorAPI("Falta la clave de Anthropic.")
        return lambda c: _post(ANTHROPIC_URL, c, {"x-api-key": k, "anthropic-version": ANTHROPIC_VERSION})
    if proveedor == "openai":
        if not k:
            raise ErrorAPI("Falta la clave de OpenAI.")
        return lambda c: de_openai(_post(OPENAI_URL, a_openai(c, "max_completion_tokens"), {"authorization": f"Bearer {k}"}))
    if proveedor == "gemini":
        if not k:
            raise ErrorAPI("Falta la clave de Gemini.")
        # Gratis, los modelos se saturan a ratos: se espera menos y se reintenta una vez; si sigue mal,
        # llamada_estructurada pasa al modelo de respaldo.
        return lambda c: de_openai(_post(GEMINI_URL, a_openai(c), {"authorization": f"Bearer {k}"},
                                         timeout=GEMINI_ESPERA, reintentos=1))
    if proveedor == "deepseek":
        if not k:
            raise ErrorAPI("Falta la clave de DeepSeek.")
        return lambda c: de_openai(_post(DEEPSEEK_URL, a_openai(c), {"authorization": f"Bearer {k}"}))
    if proveedor == "ollama":
        url = (os.environ.get("OLLAMA_URL") or cfg["ollama_url"]).rstrip("/") + "/api/chat"
        return lambda c: de_openai(_post(url, a_ollama(c, cfg), {}, timeout=cfg["tiempo_max_segundos"], reintentos=0))
    raise ErrorAPI(f"Proveedor sin transporte HTTP: {proveedor}")


def a_ollama(cuerpo: dict, cfg: dict) -> dict:
    """Cuerpo para la API nativa de Ollama (/api/chat), que permite fijar el contexto (num_ctx) y apagar el
    «pensamiento» de los modelos que lo tienen. La respuesta se adapta con `de_openai`."""
    base = a_openai(cuerpo)
    for m in base["messages"]:
        for tc in m.get("tool_calls", []) or []:
            args = tc["function"].get("arguments")
            if isinstance(args, str):
                try:
                    tc["function"]["arguments"] = json.loads(args or "{}")
                except json.JSONDecodeError:
                    tc["function"]["arguments"] = {}
        if m.get("content") is None:
            m["content"] = ""
    base.pop("tool_choice", None)  # la API nativa de Ollama no lo usa
    salida = {"model": base["model"], "messages": base["messages"], "tools": base["tools"], "stream": False,
              "options": {"num_ctx": int(cfg.get("ollama_contexto", 32768)), "temperature": 0,
                          "num_predict": int(cuerpo.get("max_tokens", 6000))}}  # sin heredar límites del modelo
    if re.match(r"(qwen3|deepseek-r1|gpt-oss|magistral)", str(base["model"])):
        salida["think"] = False
    return salida


# ------------------------------------------------------------ cuentas (CLI)
def esquema_estricto(esquema: dict) -> dict:
    """Esquema para salida estructurada estricta (OpenAI): sin campos extra y todos obligatorios."""
    e = copy.deepcopy(esquema)

    def ajustar(n):
        if isinstance(n, dict):
            if n.get("type") == "object":
                n["additionalProperties"] = False
                n["required"] = list(n.get("properties", {}))
            for v in list(n.values()):
                ajustar(v)
        elif isinstance(n, list):
            for v in n:
                ajustar(v)
    ajustar(e)
    return e


def json_de_texto(texto: str) -> dict:
    """Extrae el primer objeto JSON de un texto (admite bloques ```json)."""
    t = (texto or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", t, re.S)
    if m:
        t = m.group(1)
    else:
        a, b = t.find("{"), t.rfind("}")
        if a >= 0 and b > a:
            t = t[a:b + 1]
    try:
        return json.loads(t)
    except json.JSONDecodeError as e:
        raise ErrorAPI(f"La respuesta no es JSON válido: {texto[:200]}") from e


def _ejecutar(args: list[str], entrada: str, cfg: dict, cwd: str | None = None, ejecutar=None, quitar=()) -> subprocess.CompletedProcess:
    entorno = {k: v for k, v in os.environ.items() if k not in quitar}
    try:
        return (ejecutar or subprocess.run)(args, input=entrada, capture_output=True, text=True, encoding="utf-8",
                                            errors="replace", timeout=cfg["tiempo_max_segundos"], env=entorno, cwd=cwd)
    except subprocess.TimeoutExpired as e:
        raise ErrorAPI(f"{args[0]} tardó demasiado en responder.") from e
    except OSError as e:
        raise ErrorAPI(f"No se pudo ejecutar {args[0]}: {e}") from e


def _exe(proveedor: str) -> str:
    exe = shutil.which(EJECUTABLE[proveedor])
    if not exe:
        raise ErrorAPI(f"No está instalado `{EJECUTABLE[proveedor]}`.")
    return exe


def llamar_claude_cli(sistema: str, mensaje: str, esquema: dict, modelo: str | None = None,
                      cfg: dict | None = None, ejecutar=None) -> dict:
    cfg = cfg or cargar_config()
    args = [_exe("claude-cli"), "-p", "--output-format", "json", "--tools", "", "--no-session-persistence",
            "--setting-sources", "", "--strict-mcp-config", "--exclude-dynamic-system-prompt-sections",
            "--system-prompt", sistema, "--json-schema", json.dumps(esquema, ensure_ascii=False)]
    if modelo:
        args += ["--model", modelo]
    p = _ejecutar(args, mensaje, cfg, ejecutar=ejecutar, quitar=("ANTHROPIC_API_KEY",))
    try:
        datos = json.loads(p.stdout)
    except json.JSONDecodeError as e:
        raise ErrorAPI(f"claude no devolvió JSON: {(p.stderr or p.stdout)[:300]}") from e
    if datos.get("is_error"):
        raise ErrorAPI(f"claude respondió con error: {str(datos.get('result'))[:300]}")
    if datos.get("structured_output") is not None:
        return datos["structured_output"]
    return json_de_texto(datos.get("result", ""))


def llamar_codex_cli(sistema: str, mensaje: str, esquema: dict, modelo: str | None = None,
                     cfg: dict | None = None, ejecutar=None) -> dict:
    cfg = cfg or cargar_config()
    with tempfile.TemporaryDirectory() as tmp:
        ruta_esq, ruta_out = Path(tmp) / "esquema.json", Path(tmp) / "respuesta.json"
        ruta_esq.write_text(json.dumps(esquema_estricto(esquema), ensure_ascii=False), encoding="utf-8")
        args = [_exe("codex-cli"), "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only",
                "--color", "never", "--output-schema", str(ruta_esq), "-o", str(ruta_out)]
        if modelo:
            args += ["-m", modelo]
        args.append("-")
        entrada = (f"{sistema}\n\n# INSTRUCCIÓN\nNo ejecutes comandos ni leas archivos: todo lo que necesitas va en este "
                   f"mensaje. Responde solo con el informe en el esquema JSON pedido.\n\n{mensaje}")
        p = _ejecutar(args, entrada, cfg, cwd=tmp, ejecutar=ejecutar, quitar=("OPENAI_API_KEY",))
        if not ruta_out.exists():
            raise ErrorAPI(f"codex no entregó respuesta (código {p.returncode}): {(p.stderr or p.stdout)[-300:]}")
        return json_de_texto(ruta_out.read_text(encoding="utf-8"))


def llamar_gemini_cli(sistema: str, mensaje: str, esquema: dict, modelo: str | None = None,
                      cfg: dict | None = None, ejecutar=None) -> dict:
    cfg = cfg or cargar_config()
    args = [_exe("gemini-cli"), "-p", "Sigue las instrucciones del texto recibido y responde solo con el JSON pedido.",
            "--output-format", "json", "--skip-trust"]
    if modelo:
        args += ["-m", modelo]
    entrada = (f"{sistema}\n\n# FORMATO DE RESPUESTA\nResponde SOLO con un objeto JSON que cumpla este esquema, "
               f"sin texto adicional:\n{json.dumps(esquema, ensure_ascii=False)}\n\n{mensaje}")
    with tempfile.TemporaryDirectory() as tmp:
        p = _ejecutar(args, entrada, cfg, cwd=tmp, ejecutar=ejecutar, quitar=("GEMINI_API_KEY", "GOOGLE_API_KEY"))
    try:
        externo = json.loads(p.stdout)
        texto = externo.get("response", "") if isinstance(externo, dict) else p.stdout
        if isinstance(externo, dict) and externo.get("error"):
            raise ErrorAPI(f"gemini respondió con error: {str(externo['error'].get('message', externo['error']))[:300]}")
    except json.JSONDecodeError:
        texto = p.stdout or ""
    if not texto.strip():
        raise ErrorAPI(f"gemini no entregó respuesta: {(p.stderr or '')[-300:]}")
    return json_de_texto(texto)


def llamar_antigravity_cli(sistema: str, mensaje: str, esquema: dict, modelo: str | None = None,
                           cfg: dict | None = None, ejecutar=None) -> dict:
    """Antigravity (`agy`) con la cuenta de Google. El texto va por la entrada estándar en formato stream-json,
    porque el documento completo no cabe como argumento en Windows."""
    cfg = cfg or cargar_config()
    with tempfile.TemporaryDirectory() as tmp:
        ruta_esq = Path(tmp) / "esquema.json"
        ruta_esq.write_text(json.dumps(esquema, ensure_ascii=False), encoding="utf-8")
        args = [_exe("antigravity-cli"), "--input-format", "stream-json", "--output-format", "stream-json",
                "--disable-slash-commands", "--json-schema", str(ruta_esq)]
        if modelo:
            args += ["--model", modelo]
        args.append("-p=")
        texto = (f"{sistema}\n\n# INSTRUCCIÓN\nNo uses herramientas ni leas archivos: todo lo que necesitas va en este "
                 f"mensaje. Responde solo con el informe en el esquema JSON pedido.\n\n{mensaje}")
        entrada = json.dumps({"event": "user", "message": {"content": texto}}, ensure_ascii=False) + "\n"
        p = _ejecutar(args, entrada, cfg, cwd=tmp, ejecutar=ejecutar)
    resultado = None
    for linea in (p.stdout or "").splitlines():
        try:
            ev = json.loads(linea)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict) and ev.get("event") == "result":
            resultado = ev.get("result", {})
    if not resultado:
        raise ErrorAPI(f"agy no entregó resultado: {(p.stderr or p.stdout or '')[-300:]}")
    if resultado.get("status") != "SUCCESS":
        raise ErrorAPI(f"agy respondió con error: {str(resultado.get('error'))[:300]}")
    if resultado.get("structured_output") is not None:
        return resultado["structured_output"]
    return json_de_texto(resultado.get("response", ""))


LLAMADAS_CLI = {"claude-cli": llamar_claude_cli, "codex-cli": llamar_codex_cli,
                "antigravity-cli": llamar_antigravity_cli, "gemini-cli": llamar_gemini_cli}


def configurar_registro() -> None:
    """Guarda en agente.log (junto al programa) qué motor respondió y los errores. No se muestra en pantalla."""
    if log.handlers:
        return
    try:
        h = logging.FileHandler(carpeta_usuario() / "agente.log", encoding="utf-8")
    except OSError:
        return
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False


_modelo_caido: dict[tuple[str, str | None], float] = {}  # (motor, modelo) -> hasta cuándo ponerlo al final


def _apartar(proveedor: str, modelo: str | None, error: str) -> None:
    """Recuerda un modelo que falló: 1 h si se acabó la cuota o no existe; 5 min si estaba saturado."""
    largo = re.search(r"respondió 404|quota|RESOURCE_EXHAUSTED", error, re.I)
    _modelo_caido[(proveedor, modelo)] = time.time() + (3600 if largo else 300)


def llamada_rapida(proveedor: str, sistema: str, mensaje: str, esquema: dict, cfg: dict | None = None) -> dict:
    """Como llamada_estructurada, pero con el modelo rápido del motor si hay uno configurado."""
    cfg = cfg or cargar_config()
    rapido = cfg.get("modelos_rapidos", {}).get(proveedor) or None
    return llamada_estructurada(proveedor, sistema, mensaje, esquema, cfg=cfg, modelo=rapido)


def llamada_estructurada(proveedor: str, sistema: str, mensaje: str, esquema: dict, cfg: dict | None = None,
                         modelo: str | None = None) -> dict:
    """Una sola llamada que devuelve un JSON con el esquema dado, con cualquier motor."""
    cfg = cfg or cargar_config()
    modelo = modelo or cfg.get("modelos", {}).get(proveedor) or None
    if proveedor in LLAMADAS_CLI:
        return LLAMADAS_CLI[proveedor](sistema, mensaje, esquema, modelo=modelo, cfg=cfg)
    enviar = transporte(proveedor, cfg)
    # Modelos a intentar: el configurado y, si se queda sin cuota o no existe, los de respaldo.
    modelos = [modelo] + [m for m in cfg.get("modelos_respaldo", {}).get(proveedor, []) if m != modelo]
    # Los que fallaron hace poco (sin cuota, saturados) van al final para no perder tiempo en ellos.
    ahora = time.time()
    modelos.sort(key=lambda m: _modelo_caido.get((proveedor, m), 0) > ahora)
    ultimo = None
    for m in modelos:
        cuerpo = {"model": m or "claude-sonnet-5-5", "max_tokens": 8000, "temperature": 0, "system": sistema,
                  "tools": [{"name": "entregar", "description": "Entrega el resultado.", "input_schema": esquema}],
                  "tool_choice": {"type": "tool", "name": "entregar"},
                  "messages": [{"role": "user", "content": mensaje}]}
        try:
            for _ in range(2):
                resp = enviar(cuerpo)
                uso = next((b for b in resp.get("content", []) if b.get("type") == "tool_use"), None)
                if uso:
                    if m != modelo:
                        log.info("%s respondió con el modelo de respaldo %s", proveedor, m)
                    return uso.get("input", {})
                cuerpo["messages"] += [{"role": "assistant", "content": resp.get("content", [])},
                                       {"role": "user", "content": "Entrega el resultado llamando a `entregar`."}]
            raise ErrorAPI("El modelo no entregó el resultado estructurado.")
        except ErrorAPI as e:
            ultimo = e
            # Se prueba el siguiente modelo si este no existe, está saturado o sin cuota, o si respondió
            # pero no entregó el resultado con el formato pedido. Otros errores (clave inválida…) se propagan.
            if not re.search(r"respondió (429|404|503|500)|no entregó el resultado estructurado|tardó más", str(e)):
                raise
            _apartar(proveedor, m, str(e))
            log.warning("%s/%s no disponible (%s); se prueba el siguiente modelo", proveedor, m, str(e)[:60])
    raise ultimo or ErrorAPI("Ningún modelo respondió.")
