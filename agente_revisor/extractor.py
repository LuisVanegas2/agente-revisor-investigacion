"""Lee un .docx o .pdf y lo separa en secciones según la rúbrica."""
from __future__ import annotations

import re
from pathlib import Path

from .modelos import Documento, Parrafo, Seccion, Tabla, norm

RE_CAPTION = re.compile(r"^\s*(Tabla|Figura)\s+(\d+)\s*[\.:]", re.I)


RE_PREFIJO = re.compile(r"^(capitulo\s+[\divxlc]+\s*[\.:\-–]?\s*|[ivxlc]+[\.\)]\s+|\d+(\.\d+)*[\.\)]?\s+|[a-z][\.\)]\s+)")
RE_INDICE = re.compile(r"(	\s*\d+\s*$)|([\.…·_\s]{4,}\d+\s*$)")


def _limpiar_titulo(titulo: str) -> str:
    t = norm(titulo).strip(" :")
    for _ in range(2):  # «Capítulo 2. 2.1 Antecedentes»
        t = RE_PREFIJO.sub("", t).strip(" :")
    return t


def _clave_de(titulo: str, rubrica: dict) -> str | None:
    t = _limpiar_titulo(titulo)
    for ap in rubrica["apartados"]:
        if re.search(ap["patron"], t):
            return ap["clave"]
    return None


def _parece_titulo(texto: str) -> bool:
    """Línea corta, sin punto final y que no es una entrada de tabla de contenido."""
    t = texto.strip()
    return 0 < len(t) <= 80 and not t.endswith((".", ",", ";")) and not RE_INDICE.search(t)


def _es_indice(p) -> bool:
    nombre = norm(p.style.name) if p.style is not None else ""
    return nombre.startswith(("toc", "tdc", "contenido", "indice")) or bool(RE_INDICE.search(p.text))


def cargar(ruta: str, rubrica: dict) -> Documento:
    ext = Path(ruta).suffix.lower()
    if ext == ".docx":
        doc = _cargar_docx(ruta, rubrica)
    elif ext == ".pdf":
        doc = _cargar_pdf(ruta, rubrica)
    else:
        raise ValueError(f"Formato no soportado: {ext}. Usa .docx o .pdf")
    if not any(s.clave for s in doc.secciones):
        # No se reconoció ningún apartado: se conserva todo el texto para que la IA lo pueda leer.
        texto = doc.portada + [p.texto for s in doc.secciones for p in s.parrafos]
        doc.secciones = [Seccion(titulo="Documento completo (sin apartados reconocidos)", clave=None,
                                 parrafos=[Parrafo(t) for t in texto],
                                 tablas=[t for s in doc.secciones for t in s.tablas])]
        doc.avisos.append("No se reconocieron los títulos de los apartados. Revisa que el documento use títulos "
                          "como «Introducción», «Planteamiento del problema», «Objetivos», etc.")
    return doc


# ------------------------------------------------------------------ DOCX
def _es_h1(p, usa_estilos: bool) -> bool:
    nombre = norm(p.style.name) if p.style is not None else ""
    if nombre.startswith(("heading 1", "titulo 1")):
        return True
    if usa_estilos:
        return False
    t = p.text.strip()
    return bool(re.match(r"^\d{1,2}\.\s+\S", t)) and len(t) < 90 and not t.endswith(".")


def _cargar_docx(ruta: str, rubrica: dict) -> Documento:
    from docx import Document as D
    from docx.table import Table as T
    from docx.text.paragraph import Paragraph as P

    d = D(ruta)
    cuerpo = list(d.element.body.iterchildren())
    parrafos = [P(c, d) for c in cuerpo if c.tag.endswith("}p")]
    usa_estilos = any(_es_h1(p, True) for p in parrafos)

    doc = Documento(archivo=Path(ruta).name, titulo=None, secciones=[], formato="docx")
    actual: Seccion | None = None
    ultimo_caption = ""
    vistas: set[str] = set()
    for c in cuerpo:
        if c.tag.endswith("}p"):
            p = P(c, d)
            texto = p.text.strip()
            if texto and not _es_indice(p):
                nueva = None
                if _es_h1(p, usa_estilos):
                    nueva = Seccion(titulo=texto, clave=_clave_de(texto, rubrica))
                elif _parece_titulo(texto):
                    # Apartado de la rúbrica escrito como subtítulo, en negrita o en mayúsculas.
                    clave = _clave_de(texto, rubrica)
                    if clave and clave not in vistas and (actual is None or actual.clave != clave):
                        nueva = Seccion(titulo=texto, clave=clave)
                if nueva is not None:
                    actual = nueva
                    if nueva.clave:
                        vistas.add(nueva.clave)
                    doc.secciones.append(actual)
                    ultimo_caption = ""
                    continue
            if not texto:
                continue
            m = RE_CAPTION.match(texto)
            if m:
                doc.captions.append((m.group(1).capitalize(), int(m.group(2)), texto))
                ultimo_caption = texto
            else:
                ultimo_caption = ultimo_caption if not texto else ""
            if actual is None:
                doc.portada.append(texto)
            else:
                ppr = p._p.pPr
                lista = "list" in norm(p.style.name) or (ppr is not None and ppr.numPr is not None)
                actual.parrafos.append(Parrafo(texto, p.style.name if p.style is not None else "", lista))
        elif c.tag.endswith("}tbl"):
            t = T(c, d)
            filas = []
            for fila in t.rows:
                celdas_vistas, celdas = set(), []
                for celda in fila.cells:
                    if id(celda._tc) in celdas_vistas:
                        continue
                    celdas_vistas.add(id(celda._tc))
                    celdas.append(celda.text.strip())
                filas.append(celdas)
            num = None
            m = RE_CAPTION.match(ultimo_caption)
            if m and m.group(1).lower() == "tabla":
                num = int(m.group(2))
            tabla = Tabla(numero=num, titulo=ultimo_caption, filas=filas,
                          seccion=actual.clave if actual else None)
            if actual is not None:
                actual.tablas.append(tabla)
            ultimo_caption = ""
    doc.titulo = _titulo_docx(d, parrafos)
    return doc


def _titulo_docx(d, parrafos) -> str | None:
    """Título = el texto con la letra más grande entre los primeros párrafos."""
    mejor, tam = None, 0
    for p in parrafos[:20]:
        if not p.text.strip():
            continue
        t = 0
        for r in p.runs:
            if r.font.size:
                t = max(t, r.font.size.pt)
        if "title" in norm(p.style.name) or "titulo" == norm(p.style.name):
            t = max(t, 30)
        if t > tam:
            mejor, tam = p.text.strip(), t
    return mejor


# ------------------------------------------------------------------- PDF
def _cargar_pdf(ruta: str, rubrica: dict) -> Documento:
    import pdfplumber

    doc = Documento(archivo=Path(ruta).name, titulo=None, secciones=[], formato="pdf")
    doc.avisos.append("PDF: el conteo de palabras incluye el texto de las tablas y las tablas se "
                      "detectan de forma aproximada. Para mayor exactitud revisa el .docx.")
    actual: Seccion | None = None
    ultimo_num = 0
    vistas: set[str] = set()
    with pdfplumber.open(ruta) as pdf:
        for i, pag in enumerate(pdf.pages):
            if i == 0:
                doc.titulo = _titulo_pdf(pag)
            lineas_pag = pag.extract_text_lines() or []
            tablas_pag = []
            try:
                tablas_pag = [t for t in pag.extract_tables() if t and len(t) > 1]
            except Exception:
                pass
            captions_pag = []
            for lin in lineas_pag:
                l = lin["text"].strip()
                if not l or re.fullmatch(r"\d{1,3}", l):
                    continue
                if RE_INDICE.search(l):  # tabla de contenido
                    if actual is None:
                        doc.portada.append(l)
                    continue
                m = re.match(r"^(\d{1,2})\.\s+(\S.*)$", l)
                if m and int(m.group(1)) == ultimo_num + 1 and len(l) < 90 and not l.endswith("."):
                    ultimo_num = int(m.group(1))
                    actual = Seccion(titulo=l, clave=_clave_de(l, rubrica))
                    if actual.clave:
                        vistas.add(actual.clave)
                    doc.secciones.append(actual)
                    continue
                clave = _clave_de(l, rubrica) if _parece_titulo(l) and len(l) <= 60 else None
                if clave and clave not in vistas and (actual is None or actual.clave != clave):
                    vistas.add(clave)
                    actual = Seccion(titulo=l, clave=clave)
                    doc.secciones.append(actual)
                    continue
                if re.match(r"^Anexo\s+[A-Z]\.", l):
                    actual = Seccion(titulo=l, clave=None)
                    doc.secciones.append(actual)
                    continue
                mc = RE_CAPTION.match(l)
                if mc:
                    doc.captions.append((mc.group(1).capitalize(), int(mc.group(2)), l))
                    captions_pag.append((mc.group(1).capitalize(), int(mc.group(2)), l))
                if actual is None:
                    doc.portada.append(l)
                else:
                    vineta = l.startswith(("•", "-", "–", "●", "▪")) or bool(re.match(r"^\d{1,2}[.)]\s", l))
                    previo = actual.parrafos[-1] if actual.parrafos else None
                    # En PDF cada renglón llega por separado: si el renglón anterior no terminó la frase, este es
                    # su continuación (así un objetivo partido en dos renglones no parece dos objetivos).
                    if previo and not vineta and actual.clave != "referencias" \
                            and not previo.texto.rstrip().endswith((".", ":", "?", "!", ";")) \
                            and (l[:1].islower() or l[:1] in "(«\"“" or len(previo.texto) > 60):
                        previo.texto = previo.texto.rstrip() + " " + l
                    else:
                        actual.parrafos.append(Parrafo(l, "", vineta, round(lin["x0"], 1)))
            for j, t in enumerate(tablas_pag):
                filas = [[(c or "").replace("\n", " ").strip() for c in fila] for fila in t]
                caps = [c for c in captions_pag if c[0] == "Tabla"]
                num, tit = (caps[j][1], caps[j][2]) if j < len(caps) else (None, "")
                if actual is not None:
                    actual.tablas.append(Tabla(num, tit, filas, actual.clave))
    return doc


def _titulo_pdf(pag) -> str | None:
    palabras = pag.extract_words(extra_attrs=["size"])
    if not palabras:
        return None
    mayor = max(w["size"] for w in palabras)
    sel = [w for w in palabras if abs(w["size"] - mayor) < 0.6]
    return " ".join(w["text"] for w in sel) or None
