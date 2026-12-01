"""Revisión de referencias: citas vs lista, antigüedad, formato APA 7 básico y DOI."""
from __future__ import annotations

import difflib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date

from .modelos import Documento, Hallazgo, norm, recortar

PARADAS = {"los", "las", "del", "con", "por", "segun", "para", "una", "uno", "que", "como", "etal"}
RE_ANIO_REF = re.compile(r"\((\d{4})[a-z]?\)|\((s\.\s?f\.)\)", re.I)
RE_DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>]+")
RE_CITA_NARR = re.compile(
    r"((?:[A-ZÁÉÍÓÚÑ][\wáéíóúñü\-]+|van|de|del|la)(?:\s+(?:y|&|e|et al\.|[A-ZÁÉÍÓÚÑ][\wáéíóúñü\-]+|de|del|la))*)"
    r"\s*\((\d{4}[a-z]?|s\.\s?f\.)\)")


@dataclass
class Referencia:
    texto: str
    norm: str
    anio: str | None  # "2024" | "sf" | None
    doi: str | None
    primer_autor: str


@dataclass
class Cita:
    tokens: set
    anio: str
    texto: str


def _anio(valor: str) -> str:
    v = valor.lower().replace(" ", "")
    return "sf" if v.startswith("s.f") else v[:4]


def _tokens(texto: str) -> set[str]:
    out = set()
    for w in re.findall(r"[A-Za-zÁÉÍÓÚÑáéíóúñü0-9]+", texto):
        n = norm(w)
        if len(n) >= 3 and n not in PARADAS and not n.isdigit():
            out.add(n)
    return out


# ------------------------------------------------------------ referencias
def parsear_referencias(doc: Documento) -> list[Referencia]:
    sec = doc.seccion("referencias")
    if sec is None:
        return []
    if doc.formato == "pdf":
        lineas = _unir_lineas_pdf(sec.parrafos)
    else:
        lineas = [p.texto for p in sec.parrafos]
    refs = []
    for t in lineas:
        if not RE_ANIO_REF.search(t):
            continue
        m = RE_ANIO_REF.search(t)
        anio = _anio(m.group(1) or m.group(2))
        doi = RE_DOI.search(t)
        doi = doi.group(0).rstrip(".,;)") if doi else None
        autor = t.split("(")[0]
        refs.append(Referencia(t, norm(t), anio, doi, re.sub(r"[^a-z0-9]", "", norm(autor))))
    return refs


def _unir_lineas_pdf(parrafos) -> list[str]:
    """En PDF cada referencia ocupa varias líneas. Con sangría francesa, la primera
    línea de cada una es la que empieza más a la izquierda."""
    xs = [p.x0 for p in parrafos if p.x0 is not None]
    out, actual = [], ""
    if xs and max(xs) - min(xs) > 5:
        izq = min(xs) + 3
        for p in parrafos:
            if p.x0 is not None and p.x0 <= izq and actual:
                out.append(actual)
                actual = p.texto
            else:
                actual = (actual + " " + p.texto).strip()
    else:  # sin sangría: se parte cuando una línea parece iniciar una referencia nueva
        for p in parrafos:
            l = p.texto
            nueva = actual and re.match(r"^[A-ZÁÉÍÓÚÑ]", l) and re.search(r"\((\d{4}|s\.\s?f\.)\)", l[:160]) \
                and re.search(r"(https?://\S+|\.)$", actual)
            if nueva:
                out.append(actual)
                actual = l
            else:
                actual = (actual + " " + l).strip()
    if actual:
        out.append(actual)
    return out


# -------------------------------------------------------------- citas
def extraer_citas(doc: Documento) -> list[Cita]:
    citas: dict[tuple, Cita] = {}
    for s in doc.secciones:
        if s.clave == "referencias":
            continue
        bloques = [" ".join(p.texto for p in s.parrafos)] if doc.formato == "pdf" else [p.texto for p in s.parrafos]
        for t in bloques:
            for m in re.finditer(r"\(([^()]{3,250})\)", t):
                for seg in m.group(1).split(";"):
                    seg = re.sub(r"^(véase|ver|p\. ej\.,?)\s+", "", seg.strip(), flags=re.I)
                    mm = re.match(r"^(.+?),\s*(\d{4}[a-z]?|s\.\s?f\.)(?:[,\s].*)?$", seg)
                    if not mm:
                        continue
                    autor = mm.group(1)
                    if re.search(r"\b\d{4}\b", autor) or len(autor) > 120 or not re.search(r"[A-Za-zÁÉÍÓÚÑ]", autor):
                        continue
                    tk = _tokens(autor)
                    if tk:
                        citas[(frozenset(tk), _anio(mm.group(2)))] = Cita(tk, _anio(mm.group(2)), seg)
            for m in RE_CITA_NARR.finditer(t):
                tk = _tokens(m.group(1))
                if tk:
                    citas.setdefault((frozenset(tk), _anio(m.group(2))),
                                     Cita(tk, _anio(m.group(2)), m.group(0)))
    return list(citas.values())


def _coincide(c: Cita, r: Referencia) -> bool:
    return c.anio == r.anio and any(tk in r.norm for tk in c.tokens)


# ------------------------------------------------------------ análisis
def analizar(doc: Documento, rubrica: dict, verificar_doi: bool = True, abrir=None) -> tuple[list[Hallazgo], dict]:
    hall: list[Hallazgo] = []
    refs = parsear_referencias(doc)
    citas = extraer_citas(doc)
    info: dict = {"total": len(refs), "citas_distintas": len(citas)}
    A = "Referencias bibliográficas"
    if not refs:
        if doc.seccion("referencias") is None:
            return hall, info  # ya lo reporta reglas.py
        hall.append(Hallazgo("Crítico", A, "No se pudieron identificar referencias en la lista.",
                             donde=doc.seccion("referencias").titulo,
                             correccion="Revisa que cada referencia tenga el año entre paréntesis, formato APA 7."))
        return hall, info

    # 1. citas sin referencia y referencias sin cita
    sin_ref = [c for c in citas if not any(_coincide(c, r) for r in refs)]
    sin_cita = [r for r in refs if not any(_coincide(c, r) for c in citas)]
    info["citas_sin_referencia"] = [c.texto for c in sin_ref]
    info["referencias_sin_cita"] = [recortar(r.texto) for r in sin_cita]
    for c in sin_ref:
        hall.append(Hallazgo("Importante", A, "Hay una cita en el texto que no aparece en la lista de referencias (revisión heurística).",
                             evidencia=recortar(c.texto),
                             por_que="APA 7 exige que toda cita del texto tenga su referencia completa.",
                             correccion="Agrega la referencia o corrige el apellido o el año de la cita."))
    for r in sin_cita:
        hall.append(Hallazgo("Menor", A, "Una referencia de la lista no se encuentra citada en el texto (revisión heurística).",
                             evidencia=recortar(r.texto),
                             por_que="La lista de referencias solo debe incluir lo que se cita.",
                             correccion="Cítala donde corresponda o quítala de la lista."))

    # 2. antigüedad
    limite = rubrica.get("antiguedad_fuentes_anios", 10)
    hoy = date.today().year
    con_anio = [r for r in refs if r.anio and r.anio != "sf"]
    viejas = [r for r in con_anio if hoy - int(r.anio) > limite]
    info["con_anio"] = len(con_anio)
    info["recientes_pct"] = round(100 * (len(con_anio) - len(viejas)) / len(con_anio)) if con_anio else None
    info["antiguas"] = [(r.texto[:70], r.anio) for r in viejas]
    for r in viejas:
        hall.append(Hallazgo("Menor", A, f"Fuente de más de {limite} años ({r.anio}).", evidencia=recortar(r.texto),
                             por_que="Criterio adicional de actualidad (no lo exige la rúbrica del docente, que solo "
                                     "pide fuentes académicas y técnicas en APA 7): se prefieren fuentes recientes.",
                             correccion="Justifica que es un texto clásico o una norma vigente, o reemplázala por una fuente reciente."))
    sf = [r for r in refs if r.anio == "sf"]
    for r in sf:
        hall.append(Hallazgo("Menor", A, "Referencia sin fecha (s. f.).", evidencia=recortar(r.texto),
                             por_que="Una fuente sin fecha es difícil de verificar y de valorar como reciente.",
                             correccion="Busca la fecha de publicación o una fuente oficial con fecha."))

    # 3. APA 7 básico
    prev = ""
    for r in refs:
        if "et al." in r.texto.split("(")[0]:
            hall.append(Hallazgo("Menor", A, "En la lista de referencias no se usa «et al.»: APA 7 pide listar los autores (hasta 20).",
                                 evidencia=recortar(r.texto), correccion="Escribe todos los autores."))
        if r.primer_autor and prev and r.primer_autor < prev:
            hall.append(Hallazgo("Menor", A, "La lista no está en orden alfabético.", evidencia=recortar(r.texto),
                                 correccion="Ordena la lista por el apellido del primer autor."))
        prev = r.primer_autor or prev
        if re.search(r",\s*\d+\(\d+\)", r.texto) and not r.doi and "http" not in r.texto:
            hall.append(Hallazgo("Menor", A, "Artículo de revista sin DOI ni enlace.", evidencia=recortar(r.texto),
                                 correccion="Agrega el DOI en formato https://doi.org/..."))
    info["con_doi"] = sum(1 for r in refs if r.doi)

    # 4. DOI
    if verificar_doi:
        estados = {}
        for r in refs:
            if not r.doi:
                continue
            est = verificar_doi_crossref(r.doi, r.texto, abrir=abrir)
            estados[r.doi] = est
            if est["estado"] == "no_encontrado":
                hall.append(Hallazgo("Importante", A, "El DOI no se encontró en Crossref: puede estar mal escrito o la referencia no existir.",
                                     evidencia=r.doi, por_que="Una referencia que no se puede verificar resta credibilidad.",
                                     correccion="Verifica el DOI en https://doi.org y corrige la referencia."))
            elif est["estado"] == "titulo_distinto":
                hall.append(Hallazgo("Menor", A, "Verifica el DOI: Crossref registra un título distinto al de la referencia.",
                                     evidencia=f"{r.doi} → {recortar(est.get('titulo', ''), 80)}",
                                     por_que="Puede ser un DOI equivocado, pero también un error en los metadatos de "
                                             "Crossref (pasa con revistas que cambian el título del artículo).",
                                     correccion="Abre el DOI y compara con la forma de citar que indica el propio artículo. "
                                                "Si coincide con tu referencia, no hay que cambiar nada."))
            if est["estado"] in ("verificado", "titulo_distinto") and est.get("tiene_metadatos") and not est.get("issue"):
                m_num = re.search(r"\b(\d{1,4})\((\d{1,4})\)", r.texto)
                if m_num:
                    hall.append(Hallazgo("Menor", A, f"Verifica el número de ejemplar «{m_num.group(0)}»: Crossref no "
                                         "registra número de ejemplar para este DOI.", evidencia=recortar(r.texto, 120),
                                         por_que="Puede que el artículo solo tenga volumen; también puede faltar en Crossref.",
                                         correccion="Revisa cómo se cita el propio artículo. Si solo tiene volumen, "
                                                    "escribe solo el volumen."))
        info["doi"] = estados
        sin_red = sum(1 for e in estados.values() if e["estado"] == "sin_red")
        if sin_red:
            info["aviso_doi"] = f"No se pudo verificar {sin_red} DOI por falta de conexión: quedan como «no verificado»."
    return hall, info


def verificar_doi_crossref(doi: str, texto_ref: str, abrir=None, timeout: int = 8) -> dict:
    """Consulta Crossref. `abrir` permite inyectar una función en las pruebas."""
    url = "https://api.crossref.org/works/" + urllib.parse.quote(doi)
    abrir = abrir or (lambda u: urllib.request.urlopen(
        urllib.request.Request(u, headers={"User-Agent": "agente-revisor/1.0"}), timeout=timeout).read())
    try:
        datos = json.loads(abrir(url))
    except urllib.error.HTTPError as e:
        return {"estado": "no_encontrado" if e.code == 404 else "sin_red"}
    except Exception:
        return {"estado": "sin_red"}
    msg = datos.get("message") or {}
    titulos = [t for t in (msg.get("title") or []) if t]
    extra = {"issue": msg.get("issue"), "volume": msg.get("volume"), "tiene_metadatos": bool(msg)}
    if not titulos:
        return {"estado": "verificado", "titulo": "", **extra}
    b = norm(texto_ref)
    mejor = ("", 0.0)
    for titulo in titulos:  # Crossref puede traer varios títulos (original y traducido)
        a_ = norm(titulo)
        if a_ in b:
            return {"estado": "verificado", "titulo": titulo, **extra}
        pa = set(a_.split())
        cubre = len(pa & set(b.split())) / max(len(pa), 1)
        ratio = difflib.SequenceMatcher(None, a_, b[: len(a_) + 40]).ratio()
        puntaje = max(cubre, ratio)
        if puntaje > mejor[1]:
            mejor = (titulo, puntaje)
    return {"estado": "verificado" if mejor[1] >= 0.6 else "titulo_distinto", "titulo": mejor[0], **extra}
