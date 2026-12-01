"""Pruebas de la revisión OPCIONAL del cronograma. Ejecutar con: python -m pytest -q"""
import shutil
from pathlib import Path

import openpyxl
import pytest

from agente_revisor import cronograma as C
from agente_revisor import informe
from agente_revisor.pipeline import revisar

EJ = Path(__file__).parent / "ejemplos"
DOC_SIN = str(EJ / "avance2.docx")                     # documento sin tabla de cronograma
DOC_CON = str(EJ / "avance2_con_cronograma.docx")      # documento con la sección 11.5 (Tabla 5)
XLSX = str(EJ / "cronograma.xlsx")                     # cronograma real del proyecto
HOJA = "Cronograma de actividades"


def _vista_documento(res):
    """Lo que define la valoración del documento (no debe cambiar por el cronograma)."""
    v = informe.vista(res)
    return (v["veredicto"], v["ap"], v["g"], res.resumen,
            [(h.gravedad, h.apartado, h.problema) for h in res.hallazgos],
            [(c.apartado, c.estado) for c in res.cumplimiento])


# 1) Si el proyecto no trae cronograma, el informe no dice nada de cronograma
def test_sin_cronograma_no_aparece_nada():
    res = revisar(DOC_SIN, usar_ia=False, verificar_doi=False)
    assert res.cronograma["estado"] == "no_adjunto" and not res.cronograma["hallazgos"]
    assert "Cronograma" not in informe.a_markdown(res) and "Cronograma" not in informe.a_html(res)
    assert not any("cronograma" in a.lower() for a in res.avisos)        # no es un aviso ni un hallazgo


def test_proyecto_con_cronograma_explicacion_breve():
    res = revisar(DOC_CON, usar_ia=False, verificar_doi=False)
    md = informe.a_markdown(res)
    seccion = md.split("## 9. Cronograma del proyecto (revisión breve)", 1)[1].split("\n---", 1)[0]
    assert "Tu proyecto incluye un cronograma" in seccion and "no cambia la valoración de la rúbrica" in seccion
    assert seccion.count("\n- **") <= 6                                   # breve: pocas líneas


def test_el_cronograma_no_cambia_la_valoracion_del_documento():
    sin = revisar(DOC_SIN, usar_ia=False, verificar_doi=False)
    con = revisar(DOC_SIN, usar_ia=False, verificar_doi=False, cronograma=XLSX)
    assert con.cronograma["estado"] == "revisado"
    assert _vista_documento(sin) == _vista_documento(con)


# 2) Cronograma real con el documento que tiene la sección 11.5
def test_cronograma_real():
    res = revisar(DOC_CON, usar_ia=False, verificar_doi=False, cronograma=XLSX)
    c = res.cronograma
    assert c["estado"] == "revisado" and c["actividades"] == 14 and c["fases"] == 5
    hs = c["hallazgos"]
    assert not any(h.gravedad == "Crítico" for h in hs)
    assert not c["cronograma"].errores_formula                            # 0 errores de fórmula
    assert any("4 sprints" in a for a in c["aciertos"])                   # coincide con la Tabla 4
    assert any("2 semanas" in a for a in c["aciertos"])                   # sprints de dos semanas
    assert not any(h.gravedad == "Importante" for h in hs)                # sin contradicciones
    for h in hs:                                                          # nada afirma una «falta» no comprobada
        assert h.base == C.BASE_CODIGO and h.gravedad == "Menor"
        assert ("falta" not in h.problema.lower()) or h.problema.startswith("Verificar")


def test_cronograma_dentro_del_documento():
    res = revisar(DOC_CON, usar_ia=False, verificar_doi=False)            # sin .xlsx: usa la Tabla 5
    c = res.cronograma
    assert c["estado"] == "revisado" and c["origen"] == "documento" and c["actividades"] == 14
    assert not any(h.gravedad in ("Crítico", "Importante") for h in c["hallazgos"])


# 3) Copia dañada a propósito: fin < inicio, dependencia violada y #REF!
@pytest.fixture()
def xlsx_danado(tmp_path):
    ruta = tmp_path / "danado.xlsx"
    shutil.copy(XLSX, ruta)
    wb = openpyxl.load_workbook(ruta)
    ws = wb[HOJA]
    ws["D10"] = 2                                   # «Formulario…» empieza en la semana 3 y ahora termina en la 2
    ws["K4"] = "Depende de"
    ws["K15"] = "Corrección de fallas y revisión de accesibilidad (WCAG 2.1)"   # empieza (6) antes de que termine (8)
    ws["E6"] = "=#REF!+1"
    wb.save(ruta)
    return str(ruta)


def test_copia_danada_detecta_los_tres_errores(xlsx_danado):
    c = revisar(DOC_CON, usar_ia=False, verificar_doi=False, cronograma=xlsx_danado).cronograma
    problemas = " ".join(h.problema for h in c["hallazgos"])
    evidencias = " ".join(h.evidencia + " ".join(h.casos) for h in c["hallazgos"])
    assert "termina antes de empezar" in problemas and "D10" in evidencias
    assert "empieza antes de que termine la actividad de la que depende" in problemas and "K15" in evidencias
    assert "fórmulas con error" in problemas and "E6" in evidencias
    assert c["avisos"]                                # el archivo guardado sin recalcular se advierte, no se inventa


# 4) Un sprint de 3 semanas contradice el documento («dos semanas por sprint»)
def test_sprint_de_tres_semanas_es_importante(tmp_path):
    ruta = tmp_path / "sprint3.xlsx"
    shutil.copy(XLSX, ruta)
    wb = openpyxl.load_workbook(ruta)
    wb["Sprints"]["C6"] = "Sem. 3 a 5"
    wb.save(ruta)
    c = revisar(DOC_CON, usar_ia=False, verificar_doi=False, cronograma=str(ruta)).cronograma
    h = next(h for h in c["hallazgos"] if "sprint 2 dura 3 semanas" in h.problema)
    assert h.gravedad == "Importante" and "Sprints!C6" in h.evidencia
    assert "documento:" in h.evidencia and "dos semanas" in h.evidencia  # cita textual del documento


# 5) Formato irreconocible
def test_formato_irreconocible(tmp_path):
    ruta = tmp_path / "raro.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Columna X", "Valor Y", "Otra"])
    ws.append(["abc", 12, "zzz"])
    wb.save(ruta)
    res = revisar(DOC_SIN, usar_ia=False, verificar_doi=False, cronograma=str(ruta))
    assert res.cronograma["estado"] == "no_interpretable" and not res.cronograma["hallazgos"]
    assert "no pude interpretar su formato" in informe.a_markdown(res)


# 6) Controles sobre la revisión con IA del cronograma
def test_controles_de_la_ia_del_cronograma():
    from agente_revisor import extractor
    from agente_revisor.config import cargar_rubrica
    doc = extractor.cargar(DOC_CON, cargar_rubrica())
    r = C.revisar_cronograma(doc, XLSX)
    antes = len(r["hallazgos"])
    cita = "Los cuatro sprints de la Tabla 4 ocupan las semanas 1 a 8"
    salida = {"aciertos": [{"texto": "Es un cronograma excelente", "celda": f"'{HOJA}'!B6", "contenido_celda": "x"}],
              "hallazgos": [
        {"tipo": "Incoherencia", "gravedad": "Importante", "celda": "'Cronograma de actividades'!C13",
         "contenido_celda": "5", "cita_documento": "", "problema": "La validación empieza en la semana 5, con el formulario aún en construcción.",
         "recomendacion": "Muévela después del sprint 2."},
        {"tipo": "Incoherencia", "gravedad": "Importante", "celda": "'Cronograma de actividades'!Z99",
         "contenido_celda": "7", "cita_documento": "", "problema": "Celda inventada.", "recomendacion": "x"},
        {"tipo": "Sugerencia", "gravedad": "Menor", "celda": "'Cronograma de actividades'!B6",
         "contenido_celda": "Revisión documental y matriz de antecedentes (Tabla 1)", "cita_documento": "",
         "problema": "No aparece una actividad de capacitación.", "recomendacion": "x"},
        {"tipo": "Incoherencia", "gravedad": "Importante", "celda": "Sprints!C8", "contenido_celda": "Sem. 7 a 8",
         "cita_documento": "frase que no existe en el documento del estudiante revisado", "problema": "Cita falsa 8.",
         "recomendacion": "x"},
        {"tipo": "Incoherencia", "gravedad": "Importante", "celda": "Sprints!C8", "contenido_celda": "Sem. 7 a 8",
         "cita_documento": cita, "problema": "El sprint 4 llega a la semana 8, lo mismo que dice el documento.",
         "recomendacion": "Ninguna."}]}
    revision = {"revision": [{"id": i, "decision": "mantener", "gravedad": "Menor", "motivo": "", "cita": "",
                              "duplicado_de": -1} for i in range(2)]}
    llamadas = []

    def llamar(prov, sistema, mensaje, esquema):
        llamadas.append(esquema)
        return salida if len(llamadas) == 1 else revision
    C.revisar_con_ia(r, doc, [], "simulado", llamar=llamar)
    nuevos = r["hallazgos"][antes:]
    assert [h.problema[:20] for h in nuevos] == ["La validación empiez", "El sprint 4 llega a "]
    assert nuevos[0].gravedad == "Menor"                     # Importante sin cita del documento → Menor
    assert nuevos[1].gravedad == "Importante"                # contradicción numérica con celda y cita verificadas
    assert all(h.gravedad != "Crítico" and h.base == "Criterio de la IA" for h in nuevos)
    motivos = " ".join(r["descartadas"])
    assert "celda citada no existe" in motivos and "ausencia" in motivos and "cita del documento no existe" in motivos
    assert not any("excelente" in a for a in r["aciertos"])  # sin elogios por defecto


def test_ia_del_cronograma_no_cambia_el_documento():
    sin = revisar(DOC_CON, usar_ia=False, verificar_doi=False)
    salida = {"aciertos": [], "hallazgos": [{"tipo": "Sugerencia", "gravedad": "Menor",
              "celda": "'Cronograma de actividades'!B6", "contenido_celda": "Revisión documental y matriz de antecedentes (Tabla 1)",
              "cita_documento": "", "problema": "Podrías dividir la revisión documental en dos entregas.", "recomendacion": "x"}]}
    con = revisar(DOC_CON, usar_ia=False, verificar_doi=False, cronograma=XLSX)
    C.revisar_con_ia(con.cronograma, con.documento, [], "simulado",
                     llamar=lambda *a: salida if "hallazgos" in a[3]["properties"] else {"revision": []})
    assert _vista_documento(sin)[:4] == _vista_documento(con)[:4]
    assert any(h.origen == "ia" for h in con.cronograma["hallazgos"])


# 7) Interfaz web con el segundo campo
def test_web_con_cronograma():
    import threading
    import urllib.request
    from http.server import HTTPServer
    from agente_revisor import web
    srv = HTTPServer(("127.0.0.1", 0), web.Manejador)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        lim = "XXlimiteXX"
        partes = [(f"--{lim}\r\nContent-Disposition: form-data; name=\"archivo\"; filename=\"p.docx\"\r\n"
                   "Content-Type: application/octet-stream\r\n\r\n").encode() + Path(DOC_CON).read_bytes(),
                  (f"\r\n--{lim}\r\nContent-Disposition: form-data; name=\"cronograma\"; filename=\"c.xlsx\"\r\n"
                   "Content-Type: application/octet-stream\r\n\r\n").encode() + Path(XLSX).read_bytes()]
        cuerpo = b"".join(partes) + f"\r\n--{lim}--\r\n".encode()
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/revisar", data=cuerpo, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={lim}"})
        pagina = urllib.request.urlopen(req).read().decode()
        assert "9. Cronograma" in pagina and "c.xlsx" in pagina and "14 actividades" in pagina
    finally:
        srv.shutdown()


def test_cli_con_cronograma(tmp_path):
    from agente_revisor.__main__ import main
    assert main([DOC_CON, "--sin-ia", "--sin-doi", "--cronograma", XLSX, "--formatos", "md",
                 "--salida", str(tmp_path / "o")]) == 0
    md = (tmp_path / "o.md").read_text(encoding="utf-8")
    assert "## 9. Cronograma" in md and "cronograma.xlsx" in md



def test_celda_debe_coincidir_con_su_contenido_real():
    from agente_revisor import extractor
    from agente_revisor.config import cargar_rubrica
    cr = C.revisar_cronograma(extractor.cargar(DOC_CON, cargar_rubrica()), XLSX)["cronograma"]
    hoja = "'Cronograma de actividades'"
    assert C._celda_valida(cr, f"{hoja}!C14", "4") == f"{hoja}!C14: «4»"
    assert C._celda_valida(cr, f"{hoja}!C14", "7") is None                       # valor equivocado
    assert C._celda_valida(cr, f"{hoja}!C14", "Actividad: otra cosa | inicio=4") is None
    linea = "Actividad: Pruebas funcionales: un caso de prueba por requisito | inicio=4 | fin=8"
    ev = C._celda_valida(cr, f"{hoja}!C14", linea)                              # línea completa de esa actividad
    assert ev.startswith(f"{hoja}!B14: «Pruebas funcionales") and ev.endswith(f"{hoja}!C14: «4»")



def test_la_web_no_tiene_campo_aparte_de_cronograma():
    import threading
    import urllib.request
    from http.server import HTTPServer
    from agente_revisor import web
    srv = HTTPServer(("127.0.0.1", 0), web.Manejador)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        pagina = urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/").read().decode()
        assert 'name="cronograma"' not in pagina
    finally:
        srv.shutdown()
