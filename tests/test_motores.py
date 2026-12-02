"""Pruebas de los motores DeepSeek y Ollama, y del archivo local de claves (sin llamar a servicios reales)."""
import json
import pytest

from agente_revisor import ia, proveedores
from agente_revisor.pipeline import revisar
from pathlib import Path

EJEMPLO = str(Path(__file__).parent / "ejemplos" / "avance2.docx")


def test_config_local_de_claves_no_va_en_el_principal(tmp_path, monkeypatch):
    (tmp_path / "config_ia.json").write_text(json.dumps({"orden": ["deepseek"], "claves": {"deepseek": ""}}), encoding="utf-8")
    (tmp_path / "config_ia.local.json").write_text(json.dumps({"claves": {"deepseek": "clave-local"}}), encoding="utf-8")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = proveedores.cargar_config(tmp_path / "config_ia.json")
    assert proveedores.clave("deepseek", cfg) == "clave-local"
    assert proveedores.candidatos(cfg) == ["deepseek"]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "de-entorno")                 # la variable de entorno tiene prioridad
    assert proveedores.clave("deepseek", cfg) == "de-entorno"


def test_deepseek_usa_su_api_compatible(monkeypatch):
    enviados = []

    def falso_post(url, cuerpo, headers, timeout=300, reintentos=2):
        enviados.append((url, cuerpo, headers))
        return {"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "x", "function": {"name": "entregar_informe", "arguments": json.dumps(
                {"resumen": "R", "fortalezas": [], "hallazgos": [], "descartar": [], "tareas": []})}}]}}]}
    monkeypatch.setattr(proveedores, "_post", falso_post)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False, proveedor="deepseek", auditoria=False)
    assert res.usado_ia and res.motor == "deepseek"
    url, cuerpo, headers = enviados[0]
    assert url == proveedores.DEEPSEEK_URL and headers["authorization"] == "Bearer k"
    assert cuerpo["model"] == "deepseek-chat" and cuerpo["temperature"] == 0 and cuerpo["tools"]


def test_ollama_formato_nativo_y_respuesta():
    cfg = proveedores.cargar_config()
    cuerpo = {"model": "qwen3:4b", "system": "S", "temperature": 0, "tools": ia.HERRAMIENTAS, "messages": [
        {"role": "user", "content": "hola"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "leer_seccion",
                                           "input": {"apartado": "objetivos"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "texto"}]}]}
    o = proveedores.a_ollama(cuerpo, cfg)
    assert o["stream"] is False and o["think"] is False and o["options"]["num_ctx"] >= 32768
    assert o["messages"][2]["tool_calls"][0]["function"]["arguments"] == {"apartado": "objetivos"}  # objeto, no texto
    r = proveedores.de_openai({"message": {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "entregar_informe", "arguments": {"resumen": "ok"}}}]}})
    assert r["content"][0]["name"] == "entregar_informe" and r["content"][0]["input"] == {"resumen": "ok"}


def test_ollama_apagado_no_cuenta_como_disponible(monkeypatch):
    monkeypatch.setattr(proveedores, "_ollama_cache", {})
    cfg = dict(proveedores.cargar_config(), ollama_url="http://127.0.0.1:9")   # puerto sin servidor
    assert proveedores.disponible("ollama", cfg) is False



def test_motor_que_tarda_demasiado_pasa_al_siguiente(monkeypatch):
    def lento(*a, **k):
        raise TimeoutError("timed out")
    monkeypatch.setattr(proveedores.urllib.request, "urlopen", lento)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    with __import__("pytest").raises(proveedores.ErrorAPI):
        proveedores._post("http://x", {}, {}, timeout=1)
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False, proveedor="deepseek")   # no se cae
    assert not res.usado_ia and res.avisos


def test_gemini_pasa_al_modelo_de_respaldo_sin_cuota(monkeypatch):
    usados = []

    def falso_post(url, cuerpo, headers, timeout=300, reintentos=2):
        usados.append(cuerpo["model"])
        assert cuerpo["tool_choice"] == {"type": "function", "function": {"name": "entregar"}}
        if len(usados) == 1:
            raise proveedores.ErrorAPI("La API respondió 429: cuota")
        return {"choices": [{"message": {"tool_calls": [{"id": "x", "function": {
            "name": "entregar", "arguments": "{\"ok\": true}"}, "extra_content": {"google": {"thought_signature": "s"}}}]}}]}
    monkeypatch.setattr(proveedores, "_post", falso_post)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    cfg = dict(proveedores.cargar_config(), modelos_respaldo={"gemini": ["m1", "m2"]})
    assert proveedores.llamada_estructurada("gemini", "S", "M", {"type": "object"}, cfg=cfg, modelo="m1") == {"ok": True}
    assert usados == ["m1", "m2"]


def test_pasa_al_modelo_de_respaldo_si_no_entrega_resultado_estructurado(monkeypatch):
    usados = []

    def falso_post(url, cuerpo, headers, timeout=300, reintentos=2):
        usados.append(cuerpo["model"])
        if cuerpo["model"] == "m1":  # responde con texto, sin llamar a la herramienta
            return {"choices": [{"message": {"content": "Aquí está mi análisis…"}}]}
        return {"choices": [{"message": {"tool_calls": [{"id": "x", "function": {
            "name": "entregar", "arguments": "{\"ok\": true}"}}]}}]}
    monkeypatch.setattr(proveedores, "_post", falso_post)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    cfg = dict(proveedores.cargar_config(), modelos_respaldo={"gemini": ["m1", "m2"]})
    assert proveedores.llamada_estructurada("gemini", "S", "M", {"type": "object"}, cfg=cfg, modelo="m1") == {"ok": True}
    assert usados == ["m1", "m1", "m2"]


def test_clave_invalida_no_prueba_otros_modelos(monkeypatch):
    usados = []

    def falso_post(url, cuerpo, headers, timeout=300, reintentos=2):
        usados.append(cuerpo["model"])
        raise proveedores.ErrorAPI("La API respondió 400: API key not valid")
    monkeypatch.setattr(proveedores, "_post", falso_post)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    cfg = dict(proveedores.cargar_config(), modelos_respaldo={"gemini": ["m1", "m2"]})
    import pytest
    with pytest.raises(proveedores.ErrorAPI):
        proveedores.llamada_estructurada("gemini", "S", "M", {"type": "object"}, cfg=cfg, modelo="m1")
    assert usados == ["m1"]


def test_firma_de_pensamiento_de_gemini_se_conserva():
    r = proveedores.de_openai({"choices": [{"message": {"tool_calls": [{"id": "a", "function": {
        "name": "leer_seccion", "arguments": "{}"}, "extra_content": {"google": {"thought_signature": "firma"}}}]}}]})
    o = proveedores.a_openai({"model": "g", "messages": [{"role": "assistant", "content": r["content"]}]})
    assert o["messages"][1]["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "firma"}}


def test_sin_cuota_no_reintenta(monkeypatch):
    import io, urllib.error
    llamadas = []

    def urlopen(req, timeout=0):
        llamadas.append(1)
        raise urllib.error.HTTPError("u", 429, "x", {}, io.BytesIO(b'{"error":{"status":"RESOURCE_EXHAUSTED","message":"You exceeded your current quota"}}'))
    monkeypatch.setattr(proveedores.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(proveedores.time, "sleep", lambda s: None)
    with pytest.raises(proveedores.ErrorAPI):
        proveedores._post("http://x", {}, {}, reintentos=2)
    assert len(llamadas) == 1


def test_modelo_caido_se_prueba_al_final_en_la_siguiente_llamada(monkeypatch):
    usados = []

    def falso_post(url, cuerpo, headers, timeout=300, reintentos=2):
        usados.append(cuerpo["model"])
        if cuerpo["model"] == "m1":
            raise proveedores.ErrorAPI("La API respondió 429: quota exceeded")
        return {"choices": [{"message": {"tool_calls": [{"id": "1", "type": "function",
                "function": {"name": "entregar", "arguments": '{"ok": true}'}}]}}]}
    monkeypatch.setattr(proveedores, "_post", falso_post)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    cfg = dict(proveedores.cargar_config(), modelos_respaldo={"gemini": ["m1", "m2"]})
    for _ in range(2):
        assert proveedores.llamada_estructurada("gemini", "S", "M", {"type": "object"}, cfg=cfg, modelo="m1") == {"ok": True}
    assert usados == ["m1", "m2", "m2"]


def test_si_un_modelo_tarda_demasiado_pasa_al_siguiente(monkeypatch):
    def falso_post(url, cuerpo, headers, timeout=300, reintentos=2):
        if cuerpo["model"] == "m1":
            raise proveedores.ErrorAPI(f"{url} tardó más de {timeout} s en responder.")
        return {"choices": [{"message": {"tool_calls": [{"id": "1", "type": "function",
                "function": {"name": "entregar", "arguments": '{"ok": true}'}}]}}]}
    monkeypatch.setattr(proveedores, "_post", falso_post)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    cfg = dict(proveedores.cargar_config(), modelos_respaldo={"gemini": ["m1", "m2"]})
    assert proveedores.llamada_estructurada("gemini", "S", "M", {"type": "object"}, cfg=cfg, modelo="m1") == {"ok": True}
