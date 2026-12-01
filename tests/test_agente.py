"""Pruebas del agente. Ejecutar con: python -m pytest -q"""
import json
import threading
import urllib.request
from http.server import HTTPServer
from pathlib import Path

import pytest
from docx import Document

from agente_revisor import extractor, ia, informe, proveedores, referencias, reglas, web
from agente_revisor.config import cargar_rubrica
from agente_revisor.pipeline import revisar

EJEMPLO = str(Path(__file__).parent / "ejemplos" / "avance2.docx")
RUB = cargar_rubrica()


# ------------------------------------------------------------ documento malo
@pytest.fixture()
def doc_malo(tmp_path):
    d = Document()
    d.add_paragraph("Un título extremadamente largo que no respeta ninguna recomendación de brevedad para un "
                    "proyecto de investigación académico")
    d.add_heading("1. Introducción", 1)
    d.add_paragraph("Texto corto. " * 10)
    d.add_heading("2. Planteamiento del problema", 1)
    d.add_paragraph("Hay un problema. Según Pérez (2020) algo ocurre. Además Gómez y Ruiz (2019) lo dicen.")
    d.add_heading("4. Objetivos", 1)
    d.add_heading("Objetivo general", 2)
    d.add_paragraph("Conocer el estado de la tecnología.")
    d.add_heading("Objetivos específicos", 2)
    d.add_paragraph("Un análisis de datos.", style="List Paragraph")
    d.add_heading("10. Metodología de investigación", 1)
    d.add_paragraph("Muestreo por conveniencia, muestra probabilística de 200 personas.")
    d.add_heading("12. Referencias bibliográficas", 1)
    d.add_paragraph("Pérez, J. (2020). Un libro. Editorial.")
    d.add_paragraph("Zapata, L. (1999). Otro libro antiguo. Editorial.")
    d.add_paragraph("Álvarez, M. (2021). Fuera de orden. Editorial.")
    ruta = tmp_path / "malo.docx"
    d.save(ruta)
    return str(ruta)


def test_extrae_secciones_del_ejemplo():
    doc = extractor.cargar(EJEMPLO, RUB)
    claves = [s.clave for s in doc.secciones if s.clave]
    for k in ("introduccion", "planteamiento", "objetivos", "estado_arte", "operacionalizacion",
              "referencias", "met_investigacion", "met_desarrollo"):
        assert k in claves
    assert 300 <= doc.seccion("introduccion").palabras <= 500
    assert doc.seccion("estado_arte").palabras_tablas > 500
    assert doc.titulo and "Pamplona" in doc.titulo


def test_ejemplo_sin_hallazgos_graves():
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    # Sin críticos; las dos importantes son falencias reales del ejemplo (variable vs. escala y estrategia de búsqueda).
    assert not any(h.gravedad == "Crítico" for h in res.hallazgos)
    importantes = sorted(h.apartado for h in res.hallazgos if h.gravedad == "Importante")
    assert importantes == ["Estado del arte", "Variables / Operacionalización"]
    assert any("término experimental" in h.problema for h in res.hallazgos)
    assert all(c.estado == "Cumple" for c in res.cumplimiento)


def test_detecta_apartados_faltantes(doc_malo):
    res = revisar(doc_malo, usar_ia=False, verificar_doi=False)
    faltan = {c.apartado for c in res.cumplimiento if c.estado == "No cumple"}
    assert {"Justificación", "Marco teórico", "Estado del arte", "Operacionalización de variables"} <= faltan
    assert any(h.gravedad == "Crítico" and "Justificación" in h.problema for h in res.hallazgos)


def test_detecta_palabras_fuera_de_rango(doc_malo):
    res = revisar(doc_malo, usar_ia=False, verificar_doi=False)
    intro = next(c for c in res.cumplimiento if c.clave == "introduccion")
    assert intro.estado in ("Parcial", "No cumple") and "faltan" in intro.observacion


def test_detecta_objetivos_mal_formulados(doc_malo):
    res = revisar(doc_malo, usar_ia=False, verificar_doi=False)
    txt = " ".join(h.problema for h in res.hallazgos)
    assert "verbo" in txt  # «Conocer» no verificable y «Un análisis» sin infinitivo


def test_detecta_muestreo_contradictorio(doc_malo):
    res = revisar(doc_malo, usar_ia=False, verificar_doi=False)
    assert any(h.gravedad == "Importante" and "conveniencia" in h.problema for h in res.hallazgos)


def test_titulo_largo(doc_malo):
    res = revisar(doc_malo, usar_ia=False, verificar_doi=False)
    assert any(h.apartado == "Título" for h in res.hallazgos)


def test_citas_y_referencias(doc_malo):
    res = revisar(doc_malo, usar_ia=False, verificar_doi=False)
    info = res.referencias
    assert any("Gómez" in c for c in info["citas_sin_referencia"])        # citada, no listada
    assert any("Zapata" in r for r in info["referencias_sin_cita"])       # listada, no citada
    assert any("antigua" in h.problema or "más de 10" in h.problema for h in res.hallazgos)
    assert any("alfabético" in h.problema for h in res.hallazgos)


# ----------------------------------------------------------------------- DOI
def test_doi_verificado_y_no_encontrado():
    import urllib.error

    ok = lambda u: json.dumps({"message": {"title": ["Brecha digital en Colombia"]}}).encode()
    assert referencias.verificar_doi_crossref("10.1/x", "Autor (2026). Brecha digital en Colombia. Revista", abrir=ok)["estado"] == "verificado"
    distinto = referencias.verificar_doi_crossref("10.1/x", "Autor (2026). Otro tema totalmente distinto. Revista", abrir=ok)
    assert distinto["estado"] == "titulo_distinto"

    def no_existe(u):
        raise urllib.error.HTTPError(u, 404, "no", {}, None)
    assert referencias.verificar_doi_crossref("10.1/x", "x", abrir=no_existe)["estado"] == "no_encontrado"

    def sin_red(u):
        raise OSError("sin red")
    assert referencias.verificar_doi_crossref("10.1/x", "x", abrir=sin_red)["estado"] == "sin_red"


# ------------------------------------------------------------ bucle de la IA
def _api_simulada(guion):
    llamadas = []

    def transporte(cuerpo):
        llamadas.append(cuerpo)
        return {"content": guion[len(llamadas) - 1]}
    return transporte, llamadas


def test_bucle_ia_usa_herramientas_y_entrega():
    informe_final = {"resumen": "Resumen.", "tareas": ["Corregir X"], "preguntas": ["¿Cuántos usuarios?"],
                     "hallazgos": [{"gravedad": "Importante", "apartado": "Objetivos", "problema": "No medible",
                                    "correccion": "Reformula", "evidencia": "Conocer", "eslabon": "Pregunta → objetivos"}]}
    guion = [
        [{"type": "tool_use", "id": "t1", "name": "leer_seccion", "input": {"apartado": "objetivos"}}],
        [{"type": "tool_use", "id": "t2", "name": "leer_tabla", "input": {"numero": 2}},
         {"type": "tool_use", "id": "t3", "name": "buscar_en_documento", "input": {"patron": "Scrum"}}],
        [{"type": "tool_use", "id": "t4", "name": "entregar_informe", "input": informe_final}],
    ]
    transporte, llamadas = _api_simulada(guion)
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False, transporte=transporte)
    assert res.usado_ia and res.resumen.startswith("Tu documento cumple")
    assert any(h.origen == "ia" and h.problema == "No medible" for h in res.hallazgos)
    # la coherencia la calcula el código: un hallazgo Importante en el eslabón lo deja «Parcial»
    estados = {c["eslabon"]: c["estado"] for c in res.coherencia}
    assert estados["Pregunta → objetivos"] == "Parcial" and estados["Título → problema"] == "Coherente"
    # el modelo recibió los resultados de las tres herramientas (la lista de mensajes es compartida)
    resultados = [b["content"] for m in llamadas[-1]["messages"] if isinstance(m["content"], list)
                  for b in m["content"] if b.get("type") == "tool_result"]
    assert len(resultados) == 3
    assert "Objetivo" in resultados[0]          # leer_seccion
    assert "Variable" in resultados[1]          # leer_tabla (matriz)
    assert "Scrum" in resultados[2]             # buscar_en_documento
    assert llamadas[0]["tools"][-1]["name"] == "entregar_informe"


def test_ia_falla_y_el_agente_sigue_sin_ia(caplog):
    def roto(cuerpo):
        raise ia.ErrorAPI("clave inválida")
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False, transporte=roto)
    assert not res.usado_ia and any("No se pudo completar" in a for a in res.avisos)
    assert "clave inválida" in caplog.text  # el detalle queda en el registro
    assert res.resumen.startswith("Tu documento cumple") and "no se evaluó" in res.resumen


def test_ia_sin_clave(monkeypatch, caplog):
    monkeypatch.setattr(proveedores, "candidatos", lambda cfg=None: [])
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False)
    assert not res.usado_ia and any("No se pudo completar" in a for a in res.avisos)
    assert "configurado" in caplog.text


def test_traduccion_formato_openai():
    cuerpo = {"model": "m", "system": "S", "tools": ia.HERRAMIENTAS, "messages": [
        {"role": "user", "content": "hola"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "leer_seccion",
                                           "input": {"apartado": "objetivos"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "texto"}]}]}
    o = proveedores.a_openai(cuerpo)
    assert [m["role"] for m in o["messages"]] == ["system", "user", "assistant", "tool"]
    assert o["messages"][2]["tool_calls"][0]["function"]["name"] == "leer_seccion"
    assert o["tools"][0]["function"]["parameters"]["required"] == ["apartado"]
    r = proveedores.de_openai({"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "x", "function": {"name": "entregar_informe", "arguments": '{"resumen": "ok"}'}}]}}]})
    assert r["content"][0] == {"type": "tool_use", "id": "x", "name": "entregar_informe", "input": {"resumen": "ok"}}


def test_claude_cli_simulado(monkeypatch):
    import subprocess
    vistos = {}

    def falso(args, **kw):
        vistos["args"], vistos["entrada"] = args, kw["input"]
        salida = {"is_error": False, "structured_output": {"resumen": "R", "hallazgos": [], "coherencia": [], "tareas": ["t"]}}
        return subprocess.CompletedProcess(args, 0, json.dumps(salida), "")
    monkeypatch.setattr(proveedores.shutil, "which", lambda _: "claude")
    monkeypatch.setattr(proveedores.subprocess, "run", falso)
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False, proveedor="claude-cli")
    assert res.usado_ia and res.resumen.startswith("Tu documento cumple")
    assert "--json-schema" in vistos["args"] and "DOCUMENTO COMPLETO" in vistos["entrada"]


def test_modelo_que_no_entrega_informe(caplog):
    transporte, _ = _api_simulada([[{"type": "text", "text": "listo"}]] * 3)
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False, transporte=transporte)
    assert not res.usado_ia and "sin entregar" in caplog.text


# ------------------------------------------------------------------- informes
def test_informes(tmp_path):
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    md = informe.a_markdown(res)
    assert "Cumplimiento por apartado" in md and "Estado del arte" in md
    assert "<table>" in informe.a_html(res)
    informe.a_docx(res, str(tmp_path / "i.docx"))
    assert Document(str(tmp_path / "i.docx")).paragraphs


# ------------------------------------------------------------------ web local
def test_web_sube_archivo_y_devuelve_informe():
    srv = HTTPServer(("127.0.0.1", 0), web.Manejador)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    puerto = srv.server_address[1]
    try:
        assert b"Agente revisor" in urllib.request.urlopen(f"http://127.0.0.1:{puerto}/").read()
        limite = "XXlimiteXX"
        datos = Path(EJEMPLO).read_bytes()
        cuerpo = (f"--{limite}\r\nContent-Disposition: form-data; name=\"archivo\"; filename=\"proyecto.docx\"\r\n"
                  "Content-Type: application/octet-stream\r\n\r\n").encode() + datos + f"\r\n--{limite}--\r\n".encode()
        req = urllib.request.Request(f"http://127.0.0.1:{puerto}/revisar", data=cuerpo, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={limite}"})
        pagina = urllib.request.urlopen(req).read().decode()
        assert "Informe de revisión" in pagina and "Cumplimiento por apartado" in pagina
    finally:
        srv.shutdown()


def test_pdf_de_punta_a_punta():
    pdf = str(Path(__file__).parent / "ejemplos" / "avance2.pdf")
    res = revisar(pdf, usar_ia=False, verificar_doi=False)
    assert len(res.documento.secciones) >= 12
    assert res.referencias["total"] == 25
    assert not res.referencias["citas_sin_referencia"]
    assert any("PDF" in a for a in res.avisos)


def test_doi_con_varios_titulos_usa_el_que_coincide():
    abrir = lambda u: json.dumps({"message": {"title": ["Título en inglés", "Brecha digital en Colombia"]}}).encode()
    est = referencias.verificar_doi_crossref("10.1/x", "Autor (2026). Brecha digital en Colombia. Revista", abrir=abrir)
    assert est["estado"] == "verificado"


# ------------------------------------------------------- motores y respaldo
INFORME_OK = {"resumen": "R", "hallazgos": [], "coherencia": [], "tareas": ["t"]}


def test_respaldo_pasa_al_siguiente_motor(monkeypatch):
    usados = []

    def falla(*a, **k):
        usados.append("claude-cli"); raise proveedores.ErrorAPI("sin cupo")

    def responde(*a, **k):
        usados.append("codex-cli"); return INFORME_OK
    monkeypatch.setattr(proveedores, "candidatos", lambda cfg=None: ["claude-cli", "codex-cli"])
    monkeypatch.setitem(proveedores.LLAMADAS_CLI, "claude-cli", falla)
    monkeypatch.setitem(proveedores.LLAMADAS_CLI, "codex-cli", responde)
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False)
    assert usados == ["claude-cli", "codex-cli"] and res.usado_ia and res.motor == "codex-cli"
    # el aviso al usuario no menciona motores
    assert not any("claude" in a or "codex" in a for a in res.avisos)


def test_todos_fallan_aviso_generico(monkeypatch):
    def falla(*a, **k):
        raise proveedores.ErrorAPI("claude-cli roto")
    monkeypatch.setattr(proveedores, "candidatos", lambda cfg=None: ["claude-cli"])
    monkeypatch.setitem(proveedores.LLAMADAS_CLI, "claude-cli", falla)
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False)
    assert not res.usado_ia and res.avisos and not any("claude" in a for a in res.avisos)


def test_codex_cli_simulado(monkeypatch):
    import subprocess

    def falso(args, **kw):
        i = args.index("-o")
        Path(args[i + 1]).write_text(json.dumps(INFORME_OK), encoding="utf-8")
        esquema = json.loads(Path(args[args.index("--output-schema") + 1]).read_text(encoding="utf-8"))
        assert esquema["additionalProperties"] is False and "preguntas" in esquema["required"]
        assert "DOCUMENTO COMPLETO" in kw["input"]
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(proveedores.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(proveedores.subprocess, "run", falso)
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False, proveedor="codex-cli")
    assert res.usado_ia and res.resumen.startswith("Tu documento cumple")


def test_gemini_cli_simulado(monkeypatch):
    import subprocess

    def falso(args, **kw):
        texto = "```json\n" + json.dumps(INFORME_OK) + "\n```"
        return subprocess.CompletedProcess(args, 0, json.dumps({"response": texto}), "")
    monkeypatch.setattr(proveedores.shutil, "which", lambda _: "gemini")
    monkeypatch.setattr(proveedores.subprocess, "run", falso)
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False, proveedor="gemini-cli")
    assert res.usado_ia and res.tareas


def test_config_y_orden(tmp_path, monkeypatch):
    (tmp_path / "config_ia.json").write_text(json.dumps(
        {"orden": ["openai", "gemini"], "claves": {"gemini": "abc"}}), encoding="utf-8")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    cfg = proveedores.cargar_config(tmp_path / "config_ia.json")
    assert proveedores.candidatos(cfg) == ["gemini"]          # openai sin clave queda fuera
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    assert proveedores.candidatos(cfg) == ["openai", "gemini"]
    assert cfg["modelos"]["claude-cli"] == "sonnet"            # conserva valores por defecto


def test_pagina_no_muestra_motor():
    srv = HTTPServer(("127.0.0.1", 0), web.Manejador)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        pagina = urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/").read().decode().lower()
        assert not any(n in pagina for n in ("claude", "codex", "gemini", "openai", "chatgpt", "ollama"))
    finally:
        srv.shutdown()


def test_antigravity_cli_simulado(monkeypatch):
    import subprocess

    def falso(args, **kw):
        msg = json.loads(kw["input"])
        assert msg["event"] == "user" and "DOCUMENTO COMPLETO" in msg["message"]["content"]
        assert "--json-schema" in args and args[-1] == "-p="
        lineas = [json.dumps({"event": "init"}),
                  json.dumps({"event": "result", "result": {"status": "SUCCESS", "structured_output": INFORME_OK}})]
        return subprocess.CompletedProcess(args, 0, chr(10).join(lineas), "")
    monkeypatch.setattr(proveedores.shutil, "which", lambda _: "agy")
    monkeypatch.setattr(proveedores.subprocess, "run", falso)
    res = revisar(EJEMPLO, usar_ia=True, verificar_doi=False, proveedor="antigravity-cli")
    assert res.usado_ia and res.resumen.startswith("Tu documento cumple")


# ------------------------------------------- trabajos con otros formatos
@pytest.fixture()
def doc_otro_formato(tmp_path):
    """Sin estilos de título, títulos en mayúsculas y negrita, numeración romana, índice y sinónimos."""
    d = Document()
    d.add_paragraph("Aplicación móvil para el control de inventario en tiendas de barrio")
    d.add_paragraph("TABLA DE CONTENIDO")
    for linea in ("I. INTRODUCCIÓN ........ 3", "II. DESCRIPCIÓN DEL PROBLEMA ........ 4", "BIBLIOGRAFÍA ........ 20"):
        d.add_paragraph(linea)

    def titulo(t):
        d.add_paragraph().add_run(t).bold = True

    secciones = [("I. INTRODUCCIÓN", 320), ("II. DESCRIPCIÓN DEL PROBLEMA", 550), ("III. JUSTIFICACIÓN", 310),
                 ("Objetivo general", 40), ("IV. DELIMITACIÓN", 210), ("V. MARCO CONCEPTUAL", 1100),
                 ("VI. ANTECEDENTES", 850), ("VII. SISTEMA DE VARIABLES", 220), ("VIII. DISEÑO METODOLÓGICO", 400),
                 ("IX. METODOLOGÍA ÁGIL", 300)]
    for t, n in secciones:
        titulo(t)
        d.add_paragraph(("palabra " * n).strip() + ".")
    titulo("BIBLIOGRAFÍA")
    d.add_paragraph("Pérez, J. (2022). Un libro reciente. Editorial.")
    ruta = tmp_path / "otro.docx"
    d.save(ruta)
    return str(ruta)


def test_reconoce_otro_formato(doc_otro_formato):
    doc = extractor.cargar(doc_otro_formato, RUB)
    claves = [s.clave for s in doc.secciones]
    assert claves == ["introduccion", "planteamiento", "justificacion", "objetivos", "alcance", "marco_teorico",
                      "estado_arte", "variables", "met_investigacion", "met_desarrollo", "referencias"]
    assert doc.seccion("planteamiento").palabras == 550        # el índice no se tomó como título
    assert doc.seccion("estado_arte").palabras == 850


def test_documento_sin_titulos_conserva_texto(tmp_path):
    d = Document()
    for _ in range(5):
        d.add_paragraph("Este es un texto corrido sin ningún título reconocible para la rúbrica.")
    ruta = tmp_path / "plano.docx"
    d.save(ruta)
    res = revisar(str(ruta), usar_ia=False, verificar_doi=False)
    assert res.documento.secciones[0].palabras > 50
    assert any("No se reconocieron" in a for a in res.avisos)


def test_web_descarga_informe_word():
    srv = HTTPServer(("127.0.0.1", 0), web.Manejador)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    puerto = srv.server_address[1]
    try:
        limite = "XXlimiteXX"
        cuerpo = (f"--{limite}\r\nContent-Disposition: form-data; name=\"archivo\"; filename=\"mi proyecto.docx\"\r\n"
                  "Content-Type: application/octet-stream\r\n\r\n").encode() + Path(EJEMPLO).read_bytes() + \
                 f"\r\n--{limite}--\r\n".encode()
        req = urllib.request.Request(f"http://127.0.0.1:{puerto}/revisar", data=cuerpo, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={limite}"})
        pagina = urllib.request.urlopen(req).read().decode()
        enlace = pagina.split('href="/descargar/')[1].split('"')[0]
        r = urllib.request.urlopen(f"http://127.0.0.1:{puerto}/descargar/{enlace}")
        assert r.headers["Content-Type"].startswith("application/vnd.openxmlformats")
        assert r.read()[:2] == b"PK"   # es un .docx
    finally:
        srv.shutdown()


# ------------------------------------------------- regresiones de la revisión final
def test_textos_plurales_y_recortes():
    from agente_revisor.modelos import plural, recortar, resumen_gravedad
    assert resumen_gravedad({"Crítico": 0, "Importante": 1, "Menor": 1}) == "0 críticos, 1 importante, 1 menor"
    assert plural(2, "referencia") == "2 referencias"
    r = recortar("Hargittai, E. (2002). Second-level digital divide: Differences in people's online skills. First Monday", 60)
    assert r.endswith("…") and not r.endswith(" …") and len(r) <= 61


def test_documento_vacio_no_llama_ia(tmp_path, monkeypatch):
    def no_debe(*a, **k):
        raise AssertionError("no debía llamar a la IA")
    monkeypatch.setattr(ia, "revisar_con_ia", no_debe)
    Document().save(tmp_path / "vacio.docx")
    res = revisar(str(tmp_path / "vacio.docx"), usar_ia=True, verificar_doi=False)
    assert not res.usado_ia and any("casi no tiene texto" in a for a in res.avisos)


def test_estado_no_cumple_no_se_suaviza(tmp_path):
    d = Document()
    d.add_heading("6. Marco teórico", 1)
    d.add_paragraph("Texto sin citas. " * 20)
    d.add_heading("12. Referencias bibliográficas", 1)
    d.add_paragraph("texto que no es una referencia")
    d.save(tmp_path / "m.docx")
    res = revisar(str(tmp_path / "m.docx"), usar_ia=False, verificar_doi=False)
    est = {c.clave: c.estado for c in res.cumplimiento}
    assert est["marco_teorico"] == "No cumple" and est["referencias"] == "No cumple"


def test_cli_archivo_danado(tmp_path, capsys):
    from agente_revisor.__main__ import main
    (tmp_path / "x.docx").write_bytes(b"no es un docx")
    assert main([str(tmp_path / "x.docx"), "--sin-ia", "--sin-doi", "--salida", str(tmp_path / "o")]) == 2
    assert "No se pudo leer" in capsys.readouterr().err


def test_informe_claro_para_el_estudiante(tmp_path):
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    md = informe.a_markdown(res)
    for parte in ("Valoración general", "Lo que está bien", "Lo que debe corregir", "Plan de acción", "Prioridad"):
        assert parte in md
    assert res.fortalezas                                     # hay fortalezas automáticas
    antiguas = [h for h in res.hallazgos if "más de 10 años" in h.problema]
    assert len(antiguas) == 1 and len(antiguas[0].casos) >= 2  # fuentes antiguas agrupadas
    pagina = informe.a_html(res)
    assert "Lo que está bien" in pagina and "Verificación automática" in pagina
    informe.a_docx(res, str(tmp_path / "i.docx"))
    texto = "\n".join(p.text for p in Document(str(tmp_path / "i.docx")).paragraphs)
    assert "Lo que está bien" in texto and "Plan de acción" in texto


# ------------------------------------------------------------- confiabilidad
def test_evidencia_se_verifica_contra_el_documento():
    doc = extractor.cargar(EJEMPLO, RUB)
    texto = " ".join(ia._palabras(ia.texto_del_documento(doc)))
    ng = ia._ngramas(texto.split())
    real = next(x for x in doc.seccion("planteamiento").texto.split(".") if len(x.split()) > 10).strip()[:120]
    assert ia.evidencia_en_documento(real, ng, texto) is True
    assert ia.evidencia_en_documento("«" + real[:60] + "…»", ng, texto) is True       # comillas y puntos suspensivos
    assert ia.evidencia_en_documento("El sistema usa blockchain cuántico para votar en Marte", ng, texto) is False
    assert ia.evidencia_en_documento("Sección 10.4", ng, texto) is None                 # no es una cita


def test_ia_descarta_alertas_falsas_y_no_duplica():
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    res.hallazgos.append(reglas.Hallazgo("Importante", "Justificación", "No se identificó «Beneficiarios»."))
    i = len(res.hallazgos) - 1
    antes = len(res.hallazgos)
    doc = res.documento
    real = next(x for x in doc.seccion("planteamiento").texto.split(".") if len(x.split()) > 10).strip()[:100]
    duplicado = res.hallazgos[0].problema
    from agente_revisor.modelos import es_heuristica
    no_heur = next(k for k, x in enumerate(res.hallazgos) if not es_heuristica(x))
    salida = {"resumen": "R", "fortalezas": ["F"], "coherencia": [], "tareas": ["T"],
              "descartar": [{"id": i, "motivo": "Sí menciona a la Alcaldía y a los habitantes.", "cita": real},
                            {"id": no_heur, "motivo": "no es heurística"}],    # no es heurística: se conserva
              "hallazgos": [
                  {"gravedad": "Crítico", "apartado": "Objetivos", "problema": "El objetivo general no es verificable.",
                   "evidencia": real, "correccion": "Reformula."},
                  {"gravedad": "Importante", "apartado": "Objetivos", "problema": "Cita inventada.",
                   "evidencia": "texto que no existe en ninguna parte del proyecto revisado", "correccion": "x"},
                  {"gravedad": "Menor", "apartado": "Referencias", "problema": duplicado,
                   "correccion": "duplicado de una regla"}]}
    ia.integrar(res, salida, doc, [])
    assert len(res.descartadas) == 2 and "Beneficiarios" in res.descartadas[0]
    nuevos = [h for h in res.hallazgos if h.origen == "ia"]
    assert [h.evidencia_ok for h in nuevos] == [True]      # la cita inventada se descarta y el duplicado no entra
    assert len(res.hallazgos) == antes - 1 + 1
    assert any("no existe en el documento" in d for d in res.descartadas)
    md = informe.a_markdown(res)
    assert "cita verificada en el documento" in md


# ------------------------------------------------- honestidad: casos reales de exageración
def _con_ia(hallazgos):
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    salida = {"resumen": "R", "fortalezas": [], "coherencia": [], "tareas": [], "descartar": [], "hallazgos": hallazgos}
    ia.integrar(res, salida, res.documento, [])
    return res, {h.problema: h for h in res.hallazgos if h.origen == "ia"}


def _cita():
    doc = extractor.cargar(EJEMPLO, RUB)
    return next(x for x in doc.seccion("planteamiento").texto.split(".") if len(x.split()) > 10).strip()[:110]


def test_gravedad_calibrada_por_la_rubrica():
    c = _cita()
    res, h = _con_ia([
        {"gravedad": "Crítico", "tipo": "Debilidad metodológica", "base": "Texto del documento", "apartado": "Metodología",
         "problema": "No hay umbrales de aceptación ni historias de usuario.", "evidencia": c, "correccion": "Agrega SUS ≥ 68."},
        {"gravedad": "Crítico", "tipo": "Incumple la rúbrica", "criterio_rubrica": "Planteamiento: formulación de la pregunta",
         "base": "Texto del documento", "apartado": "Planteamiento", "problema": "La pregunta no responde al problema.",
         "evidencia": c, "correccion": "Reformula la pregunta."},
        {"gravedad": "Importante", "tipo": "Debilidad metodológica", "base": "Conocimiento externo", "apartado": "Referencias",
         "problema": "La revista de Sánchez-Zárate no es pertinente.", "correccion": "Cambia la fuente."},
        {"gravedad": "Importante", "tipo": "Sugerencia de mejora", "base": "Texto del documento", "apartado": "Formato",
         "problema": "Podría incluir un cronograma por semanas.", "correccion": "Agrega un cronograma."}])
    assert h["No hay umbrales de aceptación ni historias de usuario."].gravedad == "Importante"
    assert any("68" in n for n in h["No hay umbrales de aceptación ni historias de usuario."].notas)
    assert h["La pregunta no responde al problema."].gravedad == "Crítico"
    assert "La revista de Sánchez-Zárate no es pertinente." not in h
    assert any("revista" in d for d in res.descartadas)
    assert h["Podría incluir un cronograma por semanas."].gravedad == "Menor"


def test_no_castiga_lo_declarado_pendiente_ni_ausencias_falsas():
    doc = extractor.cargar(EJEMPLO, RUB)
    import re as _re
    pendiente = next(x for x in doc.texto_completo.split(".") if len(x.split()) > 6 and any(
        _re.search(r"(?<![a-z])" + _re.escape(m.strip()), norm_(x)) for m in ia.MARCAS_PENDIENTE)).strip()[:120]
    res, h = _con_ia([
        {"gravedad": "Importante", "tipo": "Debilidad metodológica", "base": "Texto del documento", "apartado": "Desarrollo",
         "problema": "Los sprints no tienen resultados.", "evidencia": pendiente, "correccion": "Reporta resultados."},
        {"gravedad": "Crítico", "tipo": "Incumple la rúbrica", "criterio_rubrica": "Metodología: técnicas e instrumentos",
         "base": "Ausencia en el documento", "apartado": "Metodología",
         "problema": "No se menciona el consentimiento informado.", "terminos_buscados": ["consentimiento"],
         "correccion": "Agrega el consentimiento."}])
    assert h["Los sprints no tienen resultados."].gravedad == "Menor"
    aus = h["No se menciona el consentimiento informado."]
    assert aus.gravedad == "Importante" and any("menciona" in n for n in aus.notas)


def norm_(t):
    from agente_revisor.modelos import norm
    return norm(t)


def test_auditor_solo_baja_o_descarta_con_cita():
    c = _cita()
    base = {"tipo": "Debilidad metodológica", "base": "Texto del documento", "evidencia": c, "correccion": "x"}
    res, h = _con_ia([dict(base, gravedad="Importante", apartado="A", problema="Hallazgo falso refutado."),
                      dict(base, gravedad="Importante", apartado="B", problema="Descartar sin cita real."),
                      dict(base, gravedad="Importante", apartado="C", problema="Exagerado que se baja."),
                      dict(base, gravedad="Menor", apartado="D", problema="Intento de subir gravedad.")])
    revision = {"revision": [
        {"id": 0, "decision": "descartar", "gravedad": "Menor", "motivo": "sí está", "cita": c},
        {"id": 1, "decision": "descartar", "gravedad": "Menor", "motivo": "?", "cita": "frase que no existe en el proyecto revisado"},
        {"id": 2, "decision": "bajar", "gravedad": "Menor", "motivo": "la rúbrica no lo pide", "cita": ""},
        {"id": 3, "decision": "bajar", "gravedad": "Crítico", "motivo": "subir", "cita": ""}]}
    ia.auditar(res, res.documento, [], "claude-cli", llamar=lambda *a, **k: revision)
    finales = {x.problema: x for x in res.hallazgos if x.origen == "ia"}
    assert "Hallazgo falso refutado." not in finales and any("segunda revisión" in d for d in res.descartadas)
    assert finales["Descartar sin cita real."].gravedad == "Menor"
    assert finales["Exagerado que se baja."].gravedad == "Menor"
    assert finales["Intento de subir gravedad."].gravedad == "Menor"
    assert res.auditado


def test_doi_con_titulo_distinto_es_solo_verificar():
    def abrir(url):
        return json.dumps({"message": {"title": ["Un título completamente diferente del registrado"]}}).encode()
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=True, abrir_doi=abrir)
    doi = [h for h in res.hallazgos if "DOI" in h.problema]
    assert doi and all(h.gravedad == "Menor" for h in doi)
    assert next(c for c in res.cumplimiento if c.clave == "referencias").estado == "Cumple"
    assert informe.vista(res)["veredicto"][1].startswith("Cumple la rúbrica")


def test_manipular_negado_no_es_falencia(tmp_path):
    d = Document()
    d.add_heading("10. Metodología de investigación", 1)
    d.add_paragraph("El diseño es no experimental transversal: no se manipulan variables y los datos se recogen una vez. " * 3)
    d.add_heading("7. Estado del arte", 1)
    d.add_paragraph("No se encontró ningún estudio en Pamplona. La búsqueda se hizo en Scopus y SciELO con palabras clave.")
    d.save(tmp_path / "n.docx")
    res = revisar(str(tmp_path / "n.docx"), usar_ia=False, verificar_doi=False)
    assert not any("término experimental" in h.problema for h in res.hallazgos)
    assert not any("estrategia de búsqueda" in h.problema for h in res.hallazgos)



def test_descartar_sin_cita_se_ignora_y_no_duplica_por_evidencia():
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    var = next(h for h in res.hallazgos if "se clasifica como cualitativa" in h.problema)
    idx = res.hallazgos.index(var)
    salida = {"resumen": "", "fortalezas": [], "coherencia": [], "tareas": [],
              "descartar": [{"id": idx, "motivo": "Se confirma, lo reporto yo", "cita": ""}],
              "hallazgos": [{"gravedad": "Importante", "tipo": "Debilidad metodológica", "base": "Texto del documento",
                             "apartado": "Variables", "problema": "La variable del sistema figura como cualitativa pero se mide con números.",
                             "evidencia": "Implementación de un sistema web | Independiente | Cualitativa (categórica)",
                             "correccion": "Corrige la naturaleza."}]}
    ia.integrar(res, salida, res.documento, [])
    assert var in res.hallazgos                                   # la alerta cierta no se pierde
    assert not [h for h in res.hallazgos if h.origen == "ia"]     # y la IA no la duplica



def test_no_juzga_revistas_por_el_nombre():
    res, h = _con_ia([{"gravedad": "Menor", "tipo": "Sugerencia de mejora", "base": "Conocimiento externo",
                       "apartado": "Referencias", "correccion": "Verifica.",
                       "problema": "La referencia aparece en una revista de derecho penal, lo cual es inusual para el tema."}])
    assert not h and any("nombre o el campo de la revista" in d for d in res.descartadas)



def test_ia_no_repite_lo_que_detecta_una_regla():
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    assert any("estrategia de búsqueda" in h.problema for h in res.hallazgos)
    salida = {"resumen": "", "fortalezas": [], "coherencia": [], "tareas": [], "descartar": [],
              "hallazgos": [{"gravedad": "Menor", "tipo": "Debilidad metodológica", "base": "Ausencia en el documento",
                             "apartado": "Estado del arte", "correccion": "Indica bases y términos.",
                             "problema": "Se afirma que no se encontró ningún estudio, pero no se indican bases de datos ni términos."}]}
    ia.integrar(res, salida, res.documento, [])
    assert not [h for h in res.hallazgos if h.origen == "ia"]



def test_descarte_que_admite_la_falla_se_ignora():
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    res.hallazgos.append(reglas.Hallazgo("Importante", "Justificación", "No se identificó «Beneficiarios»."))
    i = len(res.hallazgos) - 1
    doc = res.documento
    cita = next(x for x in doc.seccion("planteamiento").texto.split(".") if len(x.split()) > 10).strip()[:100]
    salida = {"resumen": "", "fortalezas": [], "coherencia": [], "tareas": [], "hallazgos": [],
              "descartar": [{"id": i, "motivo": "Parcialmente cierto: la falla es real, pero la reporto yo.", "cita": cita}]}
    ia.integrar(res, salida, doc, [])
    assert any("Beneficiarios" in h.problema for h in res.hallazgos) and not res.descartadas


# ------------------------------------------------- ronda 3: generalidad y controles
def _doc_tablas(tmp_path, nombre, var_fila, matriz_filas, estado_arte, metodologia):
    d = Document()
    d.add_heading("7. Estado del arte", 1)
    d.add_paragraph(estado_arte)
    d.add_heading("8. Variables o categorías de análisis", 1)
    d.add_paragraph("Tabla 1. Variables del estudio")
    t = d.add_table(rows=1, cols=3)
    for i, x in enumerate(("Variable", "Función", "Naturaleza")):
        t.rows[0].cells[i].text = x
    c = t.add_row().cells
    for i, x in enumerate(var_fila):
        c[i].text = x
    d.add_heading("9. Operacionalización de variables", 1)
    d.add_paragraph("Tabla 2. Matriz de operacionalización")
    m = d.add_table(rows=1, cols=6)
    for i, x in enumerate(("Variable", "Definición", "Dimensión", "Indicador", "Instrumento", "Escala o criterio")):
        m.rows[0].cells[i].text = x
    for f in matriz_filas:
        c = m.add_row().cells
        for i, x in enumerate(f):
            c[i].text = x
    d.add_heading("10. Metodología de investigación", 1)
    d.add_paragraph(metodologia)
    ruta = tmp_path / nombre
    d.save(ruta)
    return str(ruta)


REGLAS_NUEVAS = ("se clasifica como cualitativa", "estrategia de búsqueda", "término experimental")


def test_generalidad_documento_sin_esas_falencias(tmp_path):
    ruta = _doc_tablas(tmp_path, "limpio.docx",
                       ("Tiempo de atención", "Dependiente", "Cuantitativa (razón)"),
                       [("Tiempo de atención", "Minutos por trámite", "Eficiencia", "Tiempo promedio", "Registro", "Minutos")],
                       "No se encontró ningún estudio local. La búsqueda se hizo en Scopus y SciELO con las palabras clave "
                       "turnos y atención, entre 2019 y 2025.",
                       "Diseño no experimental transversal: no se manipulan variables y se observa el proceso tal como ocurre.")
    res = revisar(ruta, usar_ia=False, verificar_doi=False)
    assert not [h for h in res.hallazgos if any(r in h.problema for r in REGLAS_NUEVAS)]


def test_generalidad_cualitativa_ordinal_no_es_falso_positivo(tmp_path):
    ruta = _doc_tablas(tmp_path, "ordinal.docx",
                       ("Satisfacción del usuario", "Dependiente", "Cualitativa (ordinal)"),
                       [("Satisfacción del usuario", "Percepción", "Satisfacción", "Nivel de acuerdo", "Cuestionario",
                         "Escala Likert de 1 a 5 (ordinal)")],
                       "Se revisaron estudios de 2020 a 2025 sobre satisfacción.",
                       "Diseño no experimental.")
    res = revisar(ruta, usar_ia=False, verificar_doi=False)
    assert not [h for h in res.hallazgos if "se clasifica como cualitativa" in h.problema]


def test_evidencia_con_texto_original_y_ubicacion():
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    var = next(h for h in res.hallazgos if "se clasifica como cualitativa" in h.problema)
    assert "fila «Implementación de un sistema web»" in var.evidencia and "Cualitativa (categórica)" in var.evidencia
    man = next(h for h in res.hallazgos if "término experimental" in h.problema)
    assert "manipulará" in man.evidencia


def test_ausencia_no_cuenta_menciones_de_otros_estudios():
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    doc = res.documento
    otros = norm_(" ".join(" ".join(c for f in t.filas for c in f) for t in doc.seccion("estado_arte").tablas))
    assert "piloto" in otros
    salida = {"resumen": "", "fortalezas": [], "tareas": [], "descartar": [], "hallazgos": [
        {"gravedad": "Importante", "tipo": "Debilidad metodológica", "base": "Ausencia en el documento",
         "apartado": "Técnicas e instrumentos", "problema": "El formulario propio no tiene plan de validación.",
         "terminos_buscados": ["prueba piloto", "juicio de expertos"], "correccion": "Agrega un plan de validación."}]}
    ia.integrar(res, salida, doc, [])
    h = next(x for x in res.hallazgos if x.origen == "ia")
    assert h.gravedad == "Importante" and not h.notas


def test_fortalezas_solo_hechos_comprobables():
    res = revisar(EJEMPLO, usar_ia=False, verificar_doi=False)
    c = _cita()
    salida = {"resumen": "", "tareas": [], "descartar": [], "hallazgos": [], "fortalezas": [
        {"texto": "El planteamiento presenta síntomas y causas.", "evidencia": c},
        {"texto": "La muestra está bien razonada.", "evidencia": c},
        {"texto": "Incluye un piloto con 500 personas.", "evidencia": "texto que no existe en ninguna parte del documento"}]}
    ia.integrar(res, salida, res.documento, [])
    assert res.fortalezas == ["El planteamiento presenta síntomas y causas."]


def test_auditor_fusiona_repetidos_y_protege_regla_operacional():
    c = _cita()
    base = {"tipo": "Debilidad metodológica", "base": "Texto del documento", "evidencia": c, "correccion": "x"}
    res, h = _con_ia([
        dict(base, gravedad="Menor", apartado="Variables", problema="No se mide la relación entre el sistema y la identificación."),
        dict(base, gravedad="Menor", apartado="Variables", problema="La variable dependiente es un proceso pero se mide como condiciones."),
        dict(base, gravedad="Importante", apartado="Operacionalización",
             problema="No se define operacionalmente qué cuenta como necesidad tecnológica.")])
    revision = {"revision": [
        {"id": 0, "decision": "mantener", "gravedad": "Menor", "motivo": "", "cita": "", "duplicado_de": -1},
        {"id": 1, "decision": "mantener", "gravedad": "Menor", "motivo": "", "cita": "", "duplicado_de": 0},
        {"id": 2, "decision": "bajar", "gravedad": "Menor", "motivo": "El marco conceptual sí define necesidad.",
         "cita": "", "duplicado_de": -1}]}
    ia.auditar(res, res.documento, [], "claude-cli", llamar=lambda *a, **k: revision)
    finales = [x for x in res.hallazgos if x.origen == "ia"]
    assert len(finales) == 2 and any("se fusionó" in d for d in res.descartadas)
    oper = next(x for x in finales if "operacionalmente" in x.problema)
    assert oper.gravedad == "Importante"


def test_coherencia_y_resumen_salen_del_resultado_final():
    c = _cita()
    res, _ = _con_ia([{"gravedad": "Importante", "tipo": "Debilidad metodológica", "base": "Texto del documento",
                       "eslabon": "Objetivos → variables", "apartado": "Variables", "evidencia": c, "correccion": "x",
                       "problema": "La variable dependiente no corresponde con el objetivo general. Detalle adicional."},
                      {"gravedad": "Menor", "tipo": "Sugerencia de mejora", "base": "Texto del documento",
                       "eslabon": "Pregunta → objetivos", "apartado": "Objetivos", "evidencia": c, "correccion": "y",
                       "problema": "El verbo apoyar es poco verificable."}])
    from agente_revisor.pipeline import _coherencia, _resumen_y_plan
    estados = {x["eslabon"]: x for x in _coherencia(res)}
    assert estados["Objetivos → variables"]["estado"] == "Parcial"
    assert estados["Pregunta → objetivos"]["estado"] == "Coherente"
    assert "Observación menor" in estados["Pregunta → objetivos"]["comentario"]
    _resumen_y_plan(res)
    assert "…" not in res.resumen and "no corresponde con el objetivo general." in res.resumen


def test_referencia_con_numero_que_crossref_no_registra():
    def abrir(url):
        return json.dumps({"message": {"title": ["Brecha digital en Colombia"], "volume": "8"}}).encode()
    est = referencias.verificar_doi_crossref("10.1/x", "Autor (2021). Brecha digital en Colombia. Revista, 8(8), 1-29.", abrir=abrir)
    assert est["estado"] == "verificado" and est.get("issue") is None and est.get("tiene_metadatos")



def test_palabras_sueltas_no_son_pistas_falsas():
    c = _cita()
    res, h = _con_ia([
        {"gravedad": "Importante", "tipo": "Debilidad metodológica", "base": "Ausencia en el documento", "apartado": "Variables",
         "problema": "No se define qué respuesta o criterio convierte un dato en necesidad tecnológica.",
         "terminos_buscados": ["criterio", "umbral"], "correccion": "Define la regla."},
        {"gravedad": "Importante", "tipo": "Debilidad metodológica", "base": "Texto del documento", "apartado": "Variables",
         "problema": "No se define operacionalmente qué cuenta como necesidad.",
         "evidencia": "situación en la que una persona o comunidad presenta una carencia o limitación relacionada",
         "correccion": "Define la regla."}])
    a = h["No se define qué respuesta o criterio convierte un dato en necesidad tecnológica."]
    assert a.gravedad == "Importante" and not a.notas
    b = h.get("No se define operacionalmente qué cuenta como necesidad.")
    assert b is None or b.gravedad == "Importante"



def test_pdf_sin_falsas_alarmas_de_formato():
    res = revisar(str(Path(__file__).parent / "ejemplos" / "avance2.pdf"), usar_ia=False, verificar_doi=False)
    problemas = " ".join(h.problema for h in res.hallazgos)
    assert "no empieza con verbo en infinitivo" not in problemas       # viñetas y renglones partidos
    assert "celdas de la matriz" not in problemas and "de la matriz sin" not in problemas  # celdas combinadas
    assert all(c.estado == "Cumple" for c in res.cumplimiento)
