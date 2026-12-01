"""Agente con IA: bucle de herramientas contra la API de Claude (sin SDK, por HTTP).

El modelo recibe el índice del documento y los resultados de las reglas en código,
decide qué secciones leer con herramientas y termina llamando a `entregar_informe`.
"""
from __future__ import annotations

import json
import logging
import re

from . import proveedores
from .config import MODELO_POR_DEFECTO, cargar_prompt
from .modelos import ESLABONES, SECCIONES_PROPIAS, Documento, Hallazgo, Resultado, es_heuristica, norm
from .proveedores import ErrorAPI

log = logging.getLogger("agente_revisor")

MAX_VUELTAS = 14
MAX_CHARS_SECCION = 14000


HERRAMIENTAS = [
    {"name": "leer_seccion",
     "description": "Devuelve el texto de un apartado del documento. Acepta la clave (introduccion, planteamiento, "
                    "justificacion, objetivos, alcance, marco_teorico, estado_arte, variables, operacionalizacion, "
                    "referencias, met_investigacion, met_desarrollo) o parte del título.",
     "input_schema": {"type": "object", "properties": {"apartado": {"type": "string"}}, "required": ["apartado"]}},
    {"name": "leer_tabla",
     "description": "Devuelve las filas de una tabla del documento por su número (Tabla 1, Tabla 2...).",
     "input_schema": {"type": "object", "properties": {"numero": {"type": "integer"}}, "required": ["numero"]}},
    {"name": "buscar_en_documento",
     "description": "Busca una expresión regular en todo el documento y devuelve hasta 8 fragmentos con su apartado.",
     "input_schema": {"type": "object", "properties": {"patron": {"type": "string"}}, "required": ["patron"]}},
    {"name": "listar_referencias",
     "description": "Devuelve la lista de referencias bibliográficas del documento.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "entregar_informe",
     "description": "Entrega el informe final. Llámala una sola vez al terminar la revisión.",
     "input_schema": {
         "type": "object",
         "properties": {
             "resumen": {"type": "string", "description": "Máximo 5 líneas, dirigido al estudiante: valoración general y las 3 prioridades."},
             "fortalezas": {"type": "array", "description": "De 3 a 6 hechos comprobables bien logrados.",
                            "items": {"type": "object", "properties": {
                                "texto": {"type": "string", "description": "Hecho concreto, sin valoraciones."},
                                "evidencia": {"type": "string", "description": "Cita exacta del documento que lo muestra."}},
                                "required": ["texto", "evidencia"]}},
             "hallazgos": {"type": "array", "items": {"type": "object", "properties": {
                 "gravedad": {"type": "string", "enum": ["Crítico", "Importante", "Menor"]},
                 "apartado": {"type": "string"},
                 "donde": {"type": "string"},
                 "evidencia": {"type": "string", "description": "Cita copiada exactamente del documento (5 a 20 palabras). Vacía si es una ausencia."},
                 "tipo": {"type": "string", "enum": ["Incumple la rúbrica", "Debilidad metodológica", "Sugerencia de mejora"]},
                 "criterio_rubrica": {"type": "string", "description": "Criterio exacto de la rúbrica que se incumple; vacío si no aplica."},
                 "base": {"type": "string", "enum": ["Texto del documento", "Ausencia en el documento", "Conocimiento externo"]},
                 "eslabon": {"type": "string", "enum": ESLABONES + ["Ninguno"],
                             "description": "Eslabón de la cadena metodológica que afecta, o «Ninguno»."},
                 "terminos_buscados": {"type": "array", "items": {"type": "string"},
                                       "description": "Si es una ausencia: palabras con las que comprobaste que no está."},
                 "problema": {"type": "string"},
                 "por_que": {"type": "string"},
                 "correccion": {"type": "string"}},
                 "required": ["gravedad", "tipo", "base", "eslabon", "apartado", "problema", "correccion"]}},
             "descartar": {"type": "array", "description": "Alertas heurísticas de las reglas que resultaron falsas.",
                           "items": {"type": "object", "properties": {
                               "id": {"type": "integer"}, "motivo": {"type": "string"},
                               "cita": {"type": "string", "description": "Fragmento exacto del documento que demuestra que la alerta es falsa."}},
                               "required": ["id", "motivo", "cita"]}},
             "tareas": {"type": "array", "items": {"type": "string"},
                        "description": "Tareas priorizadas para el siguiente avance."},
             "preguntas": {"type": "array", "items": {"type": "string"},
                           "description": "Datos que faltan y que debe aclarar el estudiante."}},
         "required": ["resumen", "fortalezas", "hallazgos", "descartar", "tareas"]}},
]


# --------------------------------------------------------------- herramientas
class Herramientas:
    def __init__(self, doc: Documento, refs: list[str]):
        self.doc, self.refs = doc, refs

    def ejecutar(self, nombre: str, args: dict) -> str:
        try:
            if nombre == "leer_seccion":
                return self._seccion(args.get("apartado", ""))
            if nombre == "leer_tabla":
                return self._tabla(int(args.get("numero", 0)))
            if nombre == "buscar_en_documento":
                return self._buscar(args.get("patron", ""))
            if nombre == "listar_referencias":
                return "\n".join(f"- {r}" for r in self.refs) or "No se encontraron referencias."
        except Exception as e:  # el modelo debe poder reintentar
            return f"Error al ejecutar {nombre}: {e}"
        return f"Herramienta desconocida: {nombre}"

    def _seccion(self, q: str) -> str:
        s = self.doc.seccion(q.strip().lower()) or next(
            (x for x in self.doc.secciones if norm(q) and norm(q) in norm(x.titulo)), None)
        if s is None:
            return "No existe ese apartado. Disponibles: " + ", ".join(f"{x.clave or '-'} ({x.titulo})" for x in self.doc.secciones)
        t = s.texto
        extra = f"\n[Tablas en este apartado: {[x.numero for x in s.tablas]}]" if s.tablas else ""
        return (t[:MAX_CHARS_SECCION] + ("\n[...texto recortado...]" if len(t) > MAX_CHARS_SECCION else "")) + extra

    def _tabla(self, n: int) -> str:
        for t in self.doc.tablas:
            if t.numero == n:
                return t.titulo + "\n" + "\n".join(" | ".join(f) for f in t.filas)[:MAX_CHARS_SECCION]
        return f"No existe la Tabla {n}."

    def _buscar(self, patron: str) -> str:
        rx = re.compile(patron, re.I)
        out = []
        for s in self.doc.secciones:
            for m in rx.finditer(s.texto):
                a, b = max(0, m.start() - 80), min(len(s.texto), m.end() + 80)
                out.append(f"[{s.titulo}] …{s.texto[a:b].replace(chr(10), ' ')}…")
                if len(out) >= 8:
                    return "\n".join(out)
        return "\n".join(out) or "Sin resultados."


# -------------------------------------------------------------------- agente
def construir_contexto(doc: Documento, resultado: Resultado, rubrica: dict) -> str:
    indice = [{"clave": s.clave, "titulo": s.titulo, "palabras": s.palabras,
               "palabras_tablas": s.palabras_tablas} for s in doc.secciones]
    reglas = [{"id": i, "gravedad": h.gravedad, "apartado": h.apartado, "problema": h.problema,
               "heuristico": es_heuristica(h)} for i, h in enumerate(resultado.hallazgos)]
    cumpl = [{"apartado": c.apartado, "estado": c.estado, "observacion": c.observacion} for c in resultado.cumplimiento]
    rub = [{"apartado": a["nombre"], "min": a.get("min"), "max": a.get("max")} for a in rubrica["apartados"]]
    return ("Revisa este proyecto.\n\n"
            f"TÍTULO: {doc.titulo}\nARCHIVO: {doc.archivo}\n\n"
            f"RÚBRICA (apartados y rangos):\n{json.dumps(rub, ensure_ascii=False)}\n\n"
            f"ÍNDICE DEL DOCUMENTO:\n{json.dumps(indice, ensure_ascii=False)}\n\n"
            f"CUMPLIMIENTO SEGÚN LAS REGLAS EN CÓDIGO:\n{json.dumps(cumpl, ensure_ascii=False)}\n\n"
            "HALLAZGOS YA DETECTADOS POR LAS REGLAS (no los repitas). Los que tienen heuristico=true se basan en "
            "palabras clave: compruébalos contra el texto y, si alguno es falso (el elemento sí está, con otras "
            "palabras), ponlo en `descartar` con su id y el motivo:\n"
            f"{json.dumps(reglas, ensure_ascii=False)}\n\n"
            "Lee las secciones que necesites y termina con `entregar_informe`.")


def documento_completo(doc: Documento, refs: list[str]) -> str:
    """Todo el documento en texto, para proveedores sin herramientas (Claude Code)."""
    partes = []
    for s in doc.secciones:
        partes.append(f"=== {s.titulo} (clave: {s.clave or '-'}) ===\n{s.texto}")
        for t in s.tablas:
            partes.append(f"[{t.titulo}]\n" + "\n".join(" | ".join(f) for f in t.filas))
    partes.append("=== Lista de referencias ===\n" + "\n".join(f"- {r}" for r in refs))
    return "\n\n".join(partes)


def revisar_con_ia(doc: Documento, resultado: Resultado, rubrica: dict, refs: list[str],
                   api_key: str | None = None, modelo: str | None = None, transporte=None,
                   proveedor: str | None = None) -> dict:
    """Devuelve el dict de entregar_informe.

    Sin `proveedor`, prueba los motores configurados en orden y pasa al siguiente si uno falla.
    `transporte(cuerpo)` se inyecta en pruebas.
    """
    if transporte is not None:
        return _bucle_agente(doc, resultado, rubrica, refs, transporte, modelo or MODELO_POR_DEFECTO)
    cfg = proveedores.cargar_config()
    lista = [proveedor] if proveedor else proveedores.candidatos(cfg)
    if not lista:
        raise ErrorAPI("No hay ningún motor de IA configurado (clave de API o cuenta iniciada en este PC).")
    fallos = []
    for prov in lista:
        try:
            salida = _revisar_con(prov, doc, resultado, rubrica, refs, cfg, api_key,
                                  modelo or cfg["modelos"].get(prov) or None)
            log.info("Revisión con IA completada (%s)", prov)
            resultado.motor = prov
            return salida
        except ErrorAPI as e:
            log.warning("Falló el motor %s: %s", prov, e)
            fallos.append(f"{prov}: {e}")
    raise ErrorAPI("Ningún motor de IA respondió. " + " | ".join(fallos))


def _revisar_con(prov: str, doc, resultado, rubrica, refs, cfg, api_key, modelo) -> dict:
    # Cuentas (CLI) y motores con cuota limitada: el documento completo va en un solo mensaje (menos llamadas).
    un_mensaje = prov in proveedores.LLAMADAS_CLI or prov in cfg.get("un_solo_mensaje", [])
    if un_mensaje:
        esquema = next(t["input_schema"] for t in HERRAMIENTAS if t["name"] == "entregar_informe")
        sistema = (cargar_prompt() + "\n\n# MODO SIN HERRAMIENTAS\nEn esta revisión no tienes herramientas: "
                   "el documento completo va en el mensaje. Tu respuesta final es el informe con el esquema JSON pedido "
                   "(los mismos campos de `entregar_informe`).")
        mensaje = (construir_contexto(doc, resultado, rubrica)
                   + "\n\nDOCUMENTO COMPLETO:\n" + documento_completo(doc, refs))
        if prov in proveedores.LLAMADAS_CLI:
            salida = proveedores.LLAMADAS_CLI[prov](sistema, mensaje, esquema, modelo=modelo, cfg=cfg)
        else:
            salida = proveedores.llamada_estructurada(prov, sistema, mensaje, esquema, cfg=cfg, modelo=modelo)
    else:
        salida = _bucle_agente(doc, resultado, rubrica, refs, proveedores.transporte(prov, cfg, api_key),
                               modelo or MODELO_POR_DEFECTO)
    if not isinstance(salida, dict) or "hallazgos" not in salida:
        raise ErrorAPI("La respuesta no trae el informe esperado.")
    return salida


def _bucle_agente(doc, resultado, rubrica, refs, transporte, modelo) -> dict:
    h = Herramientas(doc, refs)
    mensajes = [{"role": "user", "content": construir_contexto(doc, resultado, rubrica)}]
    avisado = False
    for _ in range(MAX_VUELTAS):
        resp = transporte({"model": modelo, "max_tokens": 6000, "temperature": 0,
                           "system": cargar_prompt(), "tools": HERRAMIENTAS, "messages": mensajes})
        bloques = resp.get("content", [])
        mensajes.append({"role": "assistant", "content": bloques})
        usos = [b for b in bloques if b.get("type") == "tool_use"]
        final = next((b for b in usos if b["name"] == "entregar_informe"), None)
        if final:
            return final["input"]
        if not usos:
            if avisado:
                raise ErrorAPI("El modelo terminó sin entregar el informe.")
            avisado = True
            mensajes.append({"role": "user", "content": "Entrega ahora el informe llamando a `entregar_informe`."})
            continue
        mensajes.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": b["id"], "content": h.ejecutar(b["name"], b.get("input", {}))}
            for b in usos]})
    raise ErrorAPI("Se superó el máximo de vueltas sin recibir el informe.")


def _ngramas(palabras: list[str], n: int = 4) -> set[tuple]:
    return {tuple(palabras[i:i + n]) for i in range(len(palabras) - n + 1)}


def _palabras(texto: str) -> list[str]:
    return re.findall(r"[a-z0-9ñ]+", norm(texto))


def texto_propio(doc: Documento) -> str:
    """Solo las secciones donde el estudiante propone su trabajo (no el estado del arte, el marco ni las referencias,
    que describen otros estudios). Si no se reconoce ninguna, se usa todo el documento."""
    partes = []
    for s in doc.secciones:
        if s.clave in SECCIONES_PROPIAS:
            partes += [s.texto] + [" ".join(c for f in t.filas for c in f) for t in s.tablas]
    return "\n".join(partes) if partes else texto_del_documento(doc)


def texto_del_documento(doc: Documento, refs: list[str] | None = None) -> str:
    partes = [doc.titulo or ""] + doc.portada
    for s in doc.secciones:
        partes += [s.titulo, s.texto] + [" ".join(c for f in t.filas for c in f) + " " + t.titulo for t in s.tablas]
    return "\n".join(partes + list(refs or []))


def evidencia_en_documento(evidencia: str, ngramas_doc: set, palabras_doc: str) -> bool | None:
    """¿La cita existe en el documento? Tolera comillas, puntos suspensivos y pequeñas diferencias."""
    fragmentos = [f for f in re.split(r"…|\.\.\.|\|", evidencia or "") if len(_palabras(f)) >= 5]
    if not fragmentos:
        return None  # sin cita textual comprobable (por ejemplo, solo una ubicación como «Sección 10.4»)
    for f in fragmentos:
        g = _ngramas(_palabras(f))
        if sum(1 for x in g if x in ngramas_doc) / len(g) < 0.6:
            return False
    return True


# Temas que revisan las reglas en código: (patrón del hallazgo de la regla, patrón del mismo tema en la IA).
TEMAS_REGLAS = [
    (r"estrategia de busqueda", r"(no se (encontr|identific|hall)|ningun estudio|brecha).*(busqueda|bases|terminos|palabras clave|periodo)|"
                                r"(busqueda|bases de datos|terminos|palabras clave).*(no se (encontr|identific)|ningun estudio)"),
    (r"se clasifica como cualitativa", r"cualitativ.*(porcentaj|puntaj|minut|numeric|cuantitativ|escala|sus)"),
    (r"termino experimental", r"manipul"),
    (r"fuentes? tienen? mas de", r"(antigu|mas de (10|diez) anos)"),
    (r"no tienen? fecha|sin fecha", r"\(s\. ?f\.\)|sin fecha"),
]


def _mismo_tema(problema_ia: str, reglas: list) -> bool:
    p = norm(problema_ia)
    return any(re.search(rr, norm(r.problema)) and re.search(ri, p) for r in reglas for rr, ri in TEMAS_REGLAS)


def _mismo_texto(a: set, b: set) -> bool:
    """Dos evidencias que citan casi el mismo fragmento (por ejemplo, la misma fila de una tabla)."""
    return len(a) >= 5 and len(b) >= 5 and len(a & b) / min(len(a), len(b)) >= 0.8


def _parecido(a: str, b: str) -> float:
    import difflib
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


ORDEN_GRAV = {"Crítico": 0, "Importante": 1, "Menor": 2}
VALORACIONES = (r"\b(bien (razonad|planteado|fundamentad|estructurad|logrado)|excelente|muy buen|solid[oa]s?|robust[oa]s?|"
                r"impecable|riguros[oa]s?|destacad[oa]|sobresaliente|adecuad[oa]s?)")
# Hallazgos sobre la regla operacional de la unidad de análisis: una definición conceptual no los resuelve.
RE_OPERACIONAL = (r"(definicion|regla|criterio) operacional|que cuenta como|cuando (una respuesta|un dato) (cuenta|se considera)|"
                  r"no se define (operacionalmente|como se mide|que se considera)")
# Frases con las que el documento DECLARA algo como pendiente o como limitación propia (no basta la palabra suelta
# «limitación», que también aparece en definiciones como «una carencia o limitación»).
MARCAS_PENDIENTE = ("pendiente", "se reportar", "proximo avance", "siguiente avance", "se haran", "se hara ",
                    "planificad", "por ejecutar", "es una limitacion", "como limitacion", "limitacion del estudio",
                    "limitaciones del estudio", "se reconoce", "no permite generaliz", "aun no", "todavia no",
                    "en la entrega final", "se aplicara", "se aplicaran")
# Palabras demasiado genéricas para afirmar que algo «sí está» en el documento.
TERMINOS_GENERICOS = {"criterio", "criterios", "definicion", "regla", "reglas", "umbral", "plan", "validacion",
                      "instrumento", "instrumentos", "prueba", "pruebas", "datos", "variable", "variables",
                      "indicador", "indicadores", "metodo", "proceso", "analisis", "resultado", "resultados"}
RE_CIFRA = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?\s?%|\d{2,}(?:[.,]\d+)?)(?![\w])")
RE_AUTOR = re.compile(r"\b([A-ZÁÉÍÓÚÑ][a-záéíóúñ]+(?:[- ][A-ZÁÉÍÓÚÑ][a-záéíóúñ]+)?)(?: et al\.)?,? \(?((?:19|20)\d{2})\)?")


def _bajar(h: Hallazgo, a: str, nota: str) -> None:
    if ORDEN_GRAV.get(h.gravedad, 2) < ORDEN_GRAV[a]:
        h.notas.append(f"Gravedad ajustada de {h.gravedad} a {a}: {nota}")
        h.gravedad = a


def calibrar(h: Hallazgo, terminos: list, palabras_doc: str, palabras_propias: str | None = None) -> str | None:
    """Controles en código sobre un hallazgo de la IA. Devuelve un motivo si hay que descartarlo."""
    if h.evidencia_ok is False:
        return "la cita que daba como evidencia no existe en el documento."
    # No se juzga una fuente por el nombre o el campo de la revista (no se puede comprobar en el documento).
    if re.search(r"(revista|journal|publicad|anuario)", norm(h.problema)) and re.search(
            r"(inusual|no (es|parece) pertinente|poco pertinente|tematicamente|otro campo|campo distinto|"
            r"no corresponde|no academic|comercial|predatori)", norm(h.problema)):
        return "juzgaba una fuente por el nombre o el campo de la revista, algo que no se puede comprobar en el documento."
    # Gravedad según el tipo: solo lo que incumple la rúbrica puede ser crítico.
    if h.gravedad == "Crítico" and (h.tipo != "Incumple la rúbrica" or len(h.criterio) < 8):
        _bajar(h, "Importante", "solo se marca como crítico lo que incumple un criterio explícito de la rúbrica.")
    if h.tipo == "Sugerencia de mejora":
        _bajar(h, "Menor", "es una sugerencia de mejora, no un requisito.")
    if h.base == "Conocimiento externo":
        _bajar(h, "Menor", "depende de información externa al documento.")
        h.notas.append("Basado en conocimiento externo al documento: verifícalo antes de cambiar algo.")
    # Lo que el propio documento declara como pendiente o como limitación no es una falla.
    # (No aplica a la falta de una regla operacional: declararla pendiente no la resuelve.)
    if h.evidencia and not re.search(RE_OPERACIONAL, norm(h.problema)) and any(
            re.search(r"(?<![a-z])" + re.escape(m.strip()), norm(h.evidencia)) for m in MARCAS_PENDIENTE):
        _bajar(h, "Menor", "el documento ya lo declara como pendiente o como limitación.")
    # «Falta X»: si las palabras buscadas sí están en el documento, no se afirma la ausencia.
    if h.base == "Ausencia en el documento":
        donde = palabras_propias if palabras_propias is not None else palabras_doc
        encontrados = [t for t in terminos if isinstance(t, str) and len(t.strip()) >= 4
                       and " ".join(_palabras(t)) not in TERMINOS_GENERICOS
                       and re.search(r"\b" + re.escape(" ".join(_palabras(t))) + r"\b", donde)]
        if encontrados:
            # La palabra aparece, pero puede ser en otro contexto: no se afirma la ausencia como crítica y la
            # segunda revisión decide si el documento realmente lo desarrolla.
            _bajar(h, "Importante", "el documento menciona lo que se daba por ausente.")
            h.notas.append("Tu propuesta (objetivos, alcance, variables o metodología) menciona «" +
                           "», «".join(encontrados[:3]) + "»: revisa si lo desarrolla lo suficiente.")
    # Cifras o autores sugeridos que no están en el documento.
    sugerido = f"{h.correccion} {h.por_que}"
    def en_doc(t: str) -> bool:
        clave = " ".join(_palabras(t))
        return bool(clave) and re.search(r"(?<![a-z0-9ñ])" + re.escape(clave) + r"(?![a-z0-9ñ])", palabras_doc) is not None
    cifras = [c.strip() for c in RE_CIFRA.findall(sugerido) if not en_doc(c)]
    autores = [f"{a} ({y})" for a, y in RE_AUTOR.findall(sugerido) if not en_doc(a)]
    if cifras or autores:
        h.notas.append("Valores o fuentes sugeridos por el revisor que no están en tu documento (" +
                       ", ".join(dict.fromkeys(cifras + autores)) + "): verifícalos con una fuente antes de usarlos.")
    return None


def integrar(resultado: Resultado, salida: dict, doc: Documento | None = None, refs: list[str] | None = None) -> None:
    resultado.resumen = str(salida.get("resumen", "") or "")
    resultado.coherencia = []  # la calcula el código al final, a partir de los hallazgos comprobados
    resultado.tareas = [t for t in salida.get("tareas", []) or [] if isinstance(t, str) and t.strip()]
    resultado.preguntas = [p for p in salida.get("preguntas", []) or [] if isinstance(p, str) and p.strip()]
    resultado.fortalezas = []

    # 1. Alertas heurísticas que la IA comprobó como falsas: solo con una cita real que lo demuestre.
    texto_doc = texto_del_documento(doc, refs) if doc else ""
    palabras_doc = " ".join(_palabras(texto_doc))
    ngramas_doc = _ngramas(palabras_doc.split()) if doc else set()
    quitar = {}
    for d in salida.get("descartar", []) or []:
        try:
            i = int(d.get("id"))
        except (TypeError, ValueError, AttributeError):
            continue
        if not (0 <= i < len(resultado.hallazgos) and es_heuristica(resultado.hallazgos[i])):
            continue
        if re.search(r"(es real|es cierto|es cierta|se confirma|parcialmente cierto|tiene razon|es correcto|"
                     r"lo reporto|se reporta como)", norm(str(d.get("motivo", "") or ""))):
            continue  # el propio motivo reconoce que la alerta es cierta: no se descarta
        if doc is not None and not evidencia_en_documento(str(d.get("cita", "") or ""), ngramas_doc, palabras_doc):
            log.info("Descarte ignorado (sin cita comprobable): %s", resultado.hallazgos[i].problema)
            continue
        quitar[i] = str(d.get("motivo", "") or "").strip()
    for i, motivo in quitar.items():
        h = resultado.hallazgos[i]
        resultado.descartadas.append(f"{h.apartado}: {h.problema}" + (f" Motivo: {motivo}" if motivo else ""))
    resultado.hallazgos = [h for i, h in enumerate(resultado.hallazgos) if i not in quitar]
    if quitar:
        log.info("La IA descartó %d alertas heurísticas", len(quitar))

    # Fortalezas: solo hechos comprobables, con su cita en el documento y sin valoraciones.
    for f in salida.get("fortalezas", []) or []:
        texto = (f.get("texto") if isinstance(f, dict) else f) or ""
        cita = (f.get("evidencia") if isinstance(f, dict) else "") or ""
        if not str(texto).strip() or re.search(VALORACIONES, norm(str(texto))):
            continue
        if doc is not None and not evidencia_en_documento(str(cita), ngramas_doc, palabras_doc):
            continue
        resultado.fortalezas.append(str(texto).strip())

    # 2. Hallazgos de la IA: sin repetir los de las reglas, con la evidencia comprobada y la gravedad calibrada.
    palabras_propias = " ".join(_palabras(texto_propio(doc))) if doc else None
    reglas = [h for h in resultado.hallazgos if h.origen == "regla"]
    for h in salida.get("hallazgos", []) or []:
        if not isinstance(h, dict) or not str(h.get("problema", "") or "").strip():
            continue
        problema = str(h["problema"]).strip()
        evid_ia = set(_palabras(str(h.get("evidencia", "") or "")))
        if _mismo_tema(problema, reglas) or any(
                _parecido(problema, r.problema) >= 0.75 or _mismo_texto(evid_ia, set(_palabras(r.evidencia))) for r in reglas):
            continue
        if any(_parecido(problema, x.problema) >= 0.8 for x in resultado.hallazgos if x.origen == "ia"):
            continue
        evidencia = str(h.get("evidencia", "") or "").strip().strip("«»\"“”'")
        nuevo = Hallazgo(
            gravedad=h.get("gravedad") if h.get("gravedad") in ("Crítico", "Importante", "Menor") else "Menor",
            apartado=str(h.get("apartado", "") or ""), problema=problema, donde=str(h.get("donde", "") or ""),
            evidencia=evidencia, por_que=str(h.get("por_que", "") or ""),
            correccion=str(h.get("correccion", "") or ""), origen="ia",
            tipo=str(h.get("tipo", "") or ""), criterio=str(h.get("criterio_rubrica", "") or "").strip(),
            base=str(h.get("base", "") or ""),
            eslabon=h.get("eslabon") if h.get("eslabon") in ESLABONES else "",
            evidencia_ok=evidencia_en_documento(evidencia, ngramas_doc, palabras_doc) if doc else None)
        motivo = calibrar(nuevo, h.get("terminos_buscados") or [], palabras_doc, palabras_propias) if doc else None
        if motivo:
            resultado.descartadas.append(f"{nuevo.apartado}: {nuevo.problema} Motivo: {motivo}")
            continue
        resultado.hallazgos.append(nuevo)
    # Máximo 12 hallazgos de la IA: los de mayor gravedad.
    de_ia = sorted([h for h in resultado.hallazgos if h.origen == "ia"], key=lambda x: ORDEN_GRAV.get(x.gravedad, 2))
    sobran = {id(h) for h in de_ia[12:]}
    resultado.hallazgos = [h for h in resultado.hallazgos if id(h) not in sobran]
    resultado.usado_ia = True


# --------------------------------------------------------------------- auditor
SISTEMA_AUDITOR = """Eres un auditor académico independiente. Otro revisor analizó el proyecto de un estudiante y produjo
hallazgos. Tu trabajo es evitar que el estudiante reciba críticas exageradas o falsas: intenta REFUTAR cada hallazgo
leyendo el documento completo.

Para cada hallazgo decide:
- «descartar»: el documento demuestra que el hallazgo es falso (por ejemplo, lo que se dice que falta sí está).
  Es obligatorio copiar en `cita` el fragmento EXACTO del documento que lo demuestra (de 5 a 25 palabras).
- «bajar»: el hallazgo es cierto pero exagera la gravedad. Reglas: solo es Crítico si incumple un criterio
  explícito de la rúbrica; si la rúbrica no lo exige, como máximo Importante; si es opcional, de forma o depende
  de información externa, Menor; si el documento ya lo declara como pendiente o limitación, Menor.
- «mantener»: el hallazgo es cierto y su gravedad es justa.
Motivos típicos para bajar o descartar:
- Atribuye a la rúbrica algo que no exige (por ejemplo, antigüedad de las fuentes, cronograma, umbrales).
- Atribuye al documento una afirmación que no hace (por ejemplo, causalidad que el documento nunca afirma).
- Menciona fechas, páginas o datos que no están en el documento.
- Caracteriza una fuente («comercial», «no académica») sin evidencia en el texto.
- Pide algo que el documento reconoce como el vacío que el propio estudio busca llenar (datos que el proyecto producirá).
- Es una ambigüedad de redacción presentada como contradicción de fondo.
Nunca subas la gravedad ni agregues hallazgos nuevos. En `gravedad` escribe la gravedad final que propones.

No bajes a Menor un hallazgo sobre la falta de una regla OPERACIONAL (qué respuesta, umbral o criterio convierte un
dato en «necesidad», «problema» o «éxito») porque exista una definición CONCEPTUAL: definir un concepto y definir
cómo se mide son cosas distintas.
Si dos hallazgos tratan el mismo problema con otras palabras, marca el repetido con `duplicado_de` = id del otro
(conserva el más claro). Si no es repetido, pon -1.
Sé estricto con el revisor y justo con el estudiante. Responde en español."""

ESQUEMA_AUDITORIA = {
    "type": "object",
    "properties": {
        "revision": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "integer"},
        "decision": {"type": "string", "enum": ["mantener", "bajar", "descartar"]},
        "gravedad": {"type": "string", "enum": ["Crítico", "Importante", "Menor"]},
        "motivo": {"type": "string"},
        "cita": {"type": "string", "description": "Fragmento exacto del documento (obligatorio para descartar)."},
        "duplicado_de": {"type": "integer", "description": "id del hallazgo que ya dice lo mismo, o -1."}},
        "required": ["id", "decision", "gravedad", "motivo", "cita", "duplicado_de"]}}},
    "required": ["revision"]}


def auditar(resultado: Resultado, doc: Documento, refs: list[str], proveedor: str, llamar=None) -> None:
    """Segunda pasada: otra llamada a la IA intenta refutar los hallazgos. Solo puede bajar o descartar."""
    candidatos = [h for h in resultado.hallazgos if h.origen == "ia"]
    if not candidatos or not proveedor:
        return
    from .config import AQUI
    lista = [{"id": i, "gravedad": h.gravedad, "tipo": h.tipo, "criterio_rubrica": h.criterio, "apartado": h.apartado,
              "problema": h.problema, "evidencia": h.evidencia, "correccion": h.correccion,
              "controles_del_codigo": h.notas}
             for i, h in enumerate(candidatos)]
    criterios = (AQUI / "rubrica_criterios.md")
    sistema = SISTEMA_AUDITOR + ("\n\n" + criterios.read_text(encoding="utf-8") if criterios.exists() else "")
    mensaje = ("HALLAZGOS DEL REVISOR:\n" + json.dumps(lista, ensure_ascii=False) +
               "\n\nDOCUMENTO COMPLETO:\n" + documento_completo(doc, refs))
    try:
        salida = (llamar or proveedores.llamada_estructurada)(proveedor, sistema, mensaje, ESQUEMA_AUDITORIA)
    except ErrorAPI as e:
        log.warning("La auditoría no se pudo completar (%s): %s", proveedor, e)
        return
    palabras_doc = " ".join(_palabras(texto_del_documento(doc, refs)))
    ngramas_doc = _ngramas(palabras_doc.split())
    quitar = set()
    for r in (salida or {}).get("revision", []) or []:
        try:
            h = candidatos[int(r.get("id"))]
        except (TypeError, ValueError, IndexError, AttributeError):
            continue
        decision, motivo = r.get("decision"), str(r.get("motivo", "") or "").strip()
        nueva = r.get("gravedad") if r.get("gravedad") in ORDEN_GRAV else h.gravedad
        try:
            otro = candidatos[int(r.get("duplicado_de", -1))] if int(r.get("duplicado_de", -1)) >= 0 else None
        except (TypeError, ValueError, IndexError):
            otro = None
        if otro is not None and otro is not h and id(otro) not in quitar:
            # Fusión: se conserva el otro con la mayor gravedad de los dos.
            if ORDEN_GRAV.get(h.gravedad, 2) < ORDEN_GRAV.get(otro.gravedad, 2):
                otro.gravedad = h.gravedad
            quitar.add(id(h))
            resultado.descartadas.append(f"{h.apartado}: {h.problema} Motivo: repetía otra observación y se fusionó.")
            continue
        # Una definición conceptual no resuelve la falta de una regla operacional: mínimo prioridad media.
        if re.search(RE_OPERACIONAL, norm(h.problema)) and ORDEN_GRAV.get(nueva, 2) > ORDEN_GRAV["Importante"] \
                and ORDEN_GRAV.get(h.gravedad, 2) <= ORDEN_GRAV["Importante"]:
            nueva = "Importante"
            if decision == "descartar" and re.search(r"defin", norm(motivo)):
                decision = "bajar"
        if decision == "descartar":
            if evidencia_en_documento(str(r.get("cita", "") or ""), ngramas_doc, palabras_doc):
                quitar.add(id(h))
                resultado.descartadas.append(f"{h.apartado}: {h.problema} Motivo (segunda revisión): {motivo}")
                continue
            nueva = "Menor"  # quiso descartarlo sin cita comprobable: se conserva, pero como Menor
            motivo = motivo or "la segunda revisión lo puso en duda"
        if decision in ("bajar", "descartar") and ORDEN_GRAV[nueva] > ORDEN_GRAV.get(h.gravedad, 2):
            _bajar(h, nueva, f"segunda revisión: {motivo}")
    resultado.hallazgos = [h for h in resultado.hallazgos if id(h) not in quitar]
    resultado.auditado = True
    log.info("Auditoría: %d descartados, revisados %d", len(quitar), len(candidatos))
