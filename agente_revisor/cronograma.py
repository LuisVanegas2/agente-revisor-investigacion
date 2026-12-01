"""Revisión OPCIONAL del cronograma del proyecto.

Fuentes posibles:
- un archivo .xlsx adjunto (se lee dos veces con openpyxl: fórmulas y valores calculados);
- si no hay .xlsx, una tabla de cronograma dentro del propio documento (por ejemplo «Tabla 5. Cronograma…»).
Si no hay ninguna de las dos, solo se informa una línea neutra.

Las comprobaciones de este módulo son deterministas (sin IA). Sus hallazgos se reportan APARTE y no cambian el
estado general ni el resumen del documento.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .modelos import Documento, Hallazgo, norm, plural, recortar

AP = "Cronograma"
BASE_CODIGO = "Comprobado en código"
ERRORES_EXCEL = ("#REF!", "#DIV/0!", "#NAME?", "#VALUE!", "#N/A", "#NUM!", "#NULL!")
NUMEROS = {"un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7,
           "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12, "dieciseis": 16, "veinte": 20}
COLUMNAS = {  # campo -> patrón del encabezado (texto normalizado)
    "actividad": r"^(fase y )?actividad(es)?\b|^tareas?\b|^actividad o tarea",
    "inicio": r"(semana|sem\.?)\s*(de )?inicio|^inicio\b|^comienzo|^semana inicial",
    "fin": r"(semana|sem\.?)\s*(de )?(final|fin)\b|^fin(al)?\b|^termina|^semana final",
    "semanas": r"^semanas?$|^periodo$|^semanas? \(",
    "duracion": r"^duracion",
    "sprint": r"^sprints?\b",
    "estado": r"^estado\b",
    "responsable": r"^responsable",
    "porcentaje": r"% del proyecto|^porcentaje|^peso",
    "avance": r"^avance|^% de avance|^progreso",
    "depende": r"^depende|predecesor|dependencia",
}
GENERICAS = {"sistema", "proyecto", "habitantes", "necesidades", "necesidad", "tecnologicas", "tecnologica",
             "participantes", "pamplona", "informacion", "actividad", "actividades", "mediante", "relacionadas",
             "relacionada", "considerando", "durante", "estudio", "desarrollo", "documento", "seccion", "semanas"}


# ===================================================================== modelo
@dataclass
class Fila:
    hoja: str
    fila: int
    nombre: str
    celdas: dict = field(default_factory=dict)   # campo -> coordenada mostrable («Hoja!C6»)
    inicio: float | None = None
    fin: float | None = None
    duracion: float | None = None
    sprint: str = ""
    estado: str = ""
    avance: float | None = None
    porcentaje: float | None = None
    depende: str = ""
    es_fase: bool = False
    fase: str = ""

    def ref(self, campo: str = "actividad") -> str:
        return self.celdas.get(campo, f"{self.hoja}, fila {self.fila}")


@dataclass
class Cronograma:
    origen: str                                    # «xlsx» | «documento»
    archivo: str
    filas: list[Fila] = field(default_factory=list)
    contenido: dict = field(default_factory=dict)  # coordenada normalizada -> texto (para verificar evidencias)
    errores_formula: list[tuple[str, str]] = field(default_factory=list)
    sin_calcular: list[str] = field(default_factory=list)
    sprints: list[tuple[int, float, float, str]] = field(default_factory=list)  # (n, inicio, fin, celda)
    otras_hojas: list[list[Fila]] = field(default_factory=list)  # hojas tipo Gantt con inicio/fin
    notas: list[tuple[str, str]] = field(default_factory=list)  # (celda, texto)
    total_declarado: int | None = None
    total_celda: str = ""
    interpretable: bool = True

    @property
    def actividades(self) -> list[Fila]:
        return [f for f in self.filas if not f.es_fase]

    @property
    def fases(self) -> list[Fila]:
        return [f for f in self.filas if f.es_fase]

    def texto_para_ia(self) -> str:
        """El cronograma como texto con coordenadas (Hoja!Celda) para la revisión con IA."""
        L = [f"CRONOGRAMA ({self.origen}: {self.archivo})"]
        for f in self.filas:
            partes = [f"[{f.ref()}] {'FASE' if f.es_fase else 'Actividad'}: {f.nombre}"]
            for campo, val in (("inicio", f.inicio), ("fin", f.fin), ("duracion", f.duracion), ("sprint", f.sprint),
                               ("estado", f.estado), ("avance", f.avance), ("porcentaje", f.porcentaje),
                               ("depende", f.depende)):
                if val not in (None, ""):
                    partes.append(f"{f.celdas.get(campo, campo)} {campo}={_fmt(val)}")
            L.append(" | ".join(partes))
        for n, a, b, celda in self.sprints:
            L.append(f"[{celda}] Sprint {n}: semanas {_fmt(a)} a {_fmt(b)}")
        for celda, texto in self.notas:
            L.append(f"[{celda}] Nota: {texto}")
        return "\n".join(L)


def _fmt(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _clave(coord: str) -> str:
    return norm(coord).replace("'", "").replace(" ", "")


def _numero(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*%?\s*", str(v))
    return float(m.group(1).replace(",", ".")) if m else None


def _rango(texto) -> tuple[float, float] | None:
    m = re.search(r"(\d{1,3})\s*(?:a|al|-|–|hasta)\s*(\d{1,3})", norm(str(texto or "")))
    if m:
        return float(m.group(1)), float(m.group(2))
    n = _numero(texto)
    return (n, n) if n is not None else None


def _sprints_de(valor: str) -> list[int]:
    r = _rango(valor)
    if r and r[1] - r[0] < 20:
        return list(range(int(r[0]), int(r[1]) + 1))
    return []


def _mapear_encabezado(celdas: list[str]) -> dict:
    mapa = {}
    for i, c in enumerate(celdas):
        t = norm(str(c or "")).strip()
        if not t:
            continue
        for campo, rx in COLUMNAS.items():
            if campo not in mapa and re.search(rx, t):
                mapa[campo] = i
                break
    return mapa


def _es_fase(nombre: str, rellena: bool, porcentaje) -> bool:
    return bool(re.match(r"^fase\b", norm(nombre))) or porcentaje is not None or rellena


# ===================================================================== lectura .xlsx
def leer_xlsx(ruta: str) -> Cronograma:
    import openpyxl

    wf = openpyxl.load_workbook(ruta)                  # fórmulas
    wv = openpyxl.load_workbook(ruta, data_only=True)  # valores calculados
    cr = Cronograma(origen="xlsx", archivo=Path(ruta).name)

    def coord(ws, c) -> str:
        hoja = f"'{ws.title}'" if " " in ws.title else ws.title
        return f"{hoja}!{c}"

    hojas = []
    for ws in wf.worksheets:
        wsv = wv[ws.title]
        for fila in ws.iter_rows():
            for c in fila:
                if c.value is None:
                    continue
                v = wsv[c.coordinate].value
                formula = isinstance(c.value, str) and c.value.startswith("=")
                if formula and any(e in c.value for e in ERRORES_EXCEL):
                    cr.errores_formula.append((coord(ws, c.coordinate), c.value))
                elif isinstance(v, str) and v.strip() in ERRORES_EXCEL:
                    cr.errores_formula.append((coord(ws, c.coordinate), v))
                texto = v if v is not None else c.value
                cr.contenido[_clave(coord(ws, c.coordinate))] = str(texto)
                if isinstance(texto, str):
                    m = re.search(r"(\d{1,2})\s*semanas", norm(texto))
                    if m and cr.total_declarado is None and re.search(r"calendario|cronograma|semanas \(|\(\d+ semanas|"
                                                                      r"periodo|en \d+ semanas", norm(texto)):
                        cr.total_declarado, cr.total_celda = int(m.group(1)), coord(ws, c.coordinate)
        hojas.append((ws, wsv))

    def valor(ws, wsv, c):
        """Valor calculado; si falta (archivo sin recalcular) se marca y, si la fórmula es un texto literal, se usa."""
        v = wsv[c.coordinate].value
        f = c.value
        if v is None and isinstance(f, str) and f.startswith("="):
            lit = re.fullmatch(r'="([^"]*)"', f.strip())
            if lit:
                return lit.group(1)
            cr.sin_calcular.append(coord(ws, c.coordinate))
            return None
        return v

    primaria = None
    for ws, wsv in hojas:
        filas = list(ws.iter_rows())
        for i, fila in enumerate(filas[:30]):
            mapa = _mapear_encabezado([c.value for c in fila])
            if "actividad" in mapa and (("inicio" in mapa and "fin" in mapa) or "semanas" in mapa):
                tabla = _leer_filas(ws, wsv, filas[i + 1:], mapa, coord, valor)
                if primaria is None:
                    primaria = tabla
                    cr.filas = tabla
                else:
                    cr.otras_hojas.append(tabla)
                break
            if "sprint" in mapa and "semanas" in mapa and "actividad" not in mapa:
                for f in filas[i + 1:]:
                    vals = {k: (f[j] if j < len(f) else None) for k, j in mapa.items()}
                    n = _numero(valor(ws, wsv, vals["sprint"]) if vals["sprint"] is not None else None)
                    r = _rango(valor(ws, wsv, vals["semanas"])) if vals["semanas"] is not None else None
                    if n is not None and r:
                        cr.sprints.append((int(n), r[0], r[1], coord(ws, vals["semanas"].coordinate)))
                break
        # notas de cualquier hoja (texto largo que empieza con viñeta o «Nota»)
        for fila in ws.iter_rows():
            for c in fila:
                if isinstance(c.value, str) and (c.value.strip().startswith(("•", "-", "Nota")) and len(c.value) > 25):
                    cr.notas.append((coord(ws, c.coordinate), c.value.strip()))
    if primaria is None or not any(not f.es_fase for f in cr.filas):
        cr.interpretable = False
    return cr


def _leer_filas(ws, wsv, filas, mapa, coord, valor) -> list[Fila]:
    salida: list[Fila] = []
    fase_actual, vacias = "", 0
    for fila in filas:
        c_act = fila[mapa["actividad"]] if mapa["actividad"] < len(fila) else None
        nombre = valor(ws, wsv, c_act) if c_act is not None else None
        if nombre in (None, ""):
            vacias += 1
            if vacias >= 2 and salida:
                break
            continue
        vacias = 0
        nombre = str(nombre).strip()
        t = norm(nombre)
        if re.match(r"^(total|notas?:?|detalle)\b", t) or nombre.startswith("•"):
            if re.match(r"^total", t):
                continue
            break
        f = Fila(hoja=ws.title, fila=c_act.row, nombre=nombre)
        for campo, j in mapa.items():
            if j < len(fila) and fila[j] is not None:
                f.celdas[campo] = coord(ws, fila[j].coordinate)
        get = lambda campo: valor(ws, wsv, fila[mapa[campo]]) if campo in mapa and mapa[campo] < len(fila) else None  # noqa: E731
        f.inicio, f.fin = _numero(get("inicio")), _numero(get("fin"))
        if f.inicio is None and f.fin is None and "semanas" in mapa:
            r = _rango(get("semanas"))
            if r:
                f.inicio, f.fin = r
        f.duracion = _numero(get("duracion"))
        f.sprint = str(get("sprint") or "").strip()
        f.estado = str(get("estado") or "").strip()
        av = get("avance")
        f.avance = _numero(av)
        f.porcentaje = _numero(get("porcentaje"))
        f.depende = str(get("depende") or "").strip()
        rellena = bool(c_act.fill is not None and c_act.fill.fill_type and
                       str(c_act.fill.fgColor.rgb or "") not in ("00000000", "FFFFFFFF")) if hasattr(c_act, "fill") else False
        f.es_fase = _es_fase(nombre, rellena, f.porcentaje)
        if f.es_fase:
            fase_actual = nombre
        f.fase = fase_actual
        salida.append(f)
    return salida


# ===================================================================== cronograma dentro del documento
def desde_documento(doc: Documento) -> Cronograma | None:
    """Busca en el documento una tabla de cronograma (actividad + semanas/inicio/fin)."""
    for t in doc.tablas:
        if not t.filas:
            continue
        mapa = _mapear_encabezado(t.filas[0])
        if "actividad" not in mapa or not (("inicio" in mapa and "fin" in mapa) or "semanas" in mapa):
            continue
        nombre_tabla = (t.titulo.split(".")[0] if t.titulo else "Tabla de cronograma")
        cr = Cronograma(origen="documento", archivo=t.titulo or nombre_tabla)
        fase = ""
        for k, f in enumerate(t.filas[1:], start=2):
            def celda(campo):
                j = mapa.get(campo)
                return f[j] if j is not None and j < len(f) else None
            nombre = (celda("actividad") or "").strip()
            if not nombre:
                continue
            fila = Fila(hoja=nombre_tabla, fila=k, nombre=nombre)
            for campo in mapa:
                fila.celdas[campo] = f"{nombre_tabla}, fila {k}, columna «{t.filas[0][mapa[campo]]}»"
                cr.contenido[_clave(fila.celdas[campo])] = str(celda(campo) or "")
            fila.celdas["actividad"] = f"{nombre_tabla}, fila {k}"
            cr.contenido[_clave(fila.celdas["actividad"])] = nombre
            if "semanas" in mapa:
                r = _rango(celda("semanas"))
                if r:
                    fila.inicio, fila.fin = r
            else:
                fila.inicio, fila.fin = _numero(celda("inicio")), _numero(celda("fin"))
            fila.duracion = _numero(celda("duracion"))
            fila.sprint = (celda("sprint") or "").strip()
            fila.estado = (celda("estado") or "").strip()
            fila.avance = _numero(celda("avance"))
            fila.porcentaje = _numero(celda("porcentaje"))
            fila.depende = (celda("depende") or "").strip()
            fila.es_fase = bool(re.match(r"^fase\b", norm(nombre)))
            if fila.es_fase:
                fase = nombre
            fila.fase = fase
            cr.filas.append(fila)
        cr.interpretable = bool(cr.actividades)
        return cr
    return None


# ===================================================================== utilidades de texto
def _stems(texto: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-z0-9ñ]+", norm(texto)) if len(w) >= 6 and w not in GENERICAS}


def _parecido(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if a in b or b in a:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _cita_doc(doc: Documento, patron: str) -> str:
    from .modelos import localizar
    return localizar(doc, patron)


def _texto_doc(doc: Documento) -> str:
    return norm(doc.texto_completo + " " + " ".join(" ".join(" ".join(f) for f in t.filas) for t in doc.tablas))


def _rf(texto: str) -> list[int]:
    """«RF-01 a RF-04», «RF-05 y RF-06» → [1, 2, 3, 4] / [5, 6]."""
    t = norm(texto)
    salida = []
    for a, b in re.findall(r"rf-?(\d{1,3})\s*(?:a|al|-|–)\s*rf-?(\d{1,3})", t):
        salida += list(range(int(a), int(b) + 1))
    salida += [int(x) for x in re.findall(r"rf-?(\d{1,3})", t)]
    return sorted(set(salida))


# ===================================================================== comprobaciones en código
def _h(gravedad, tipo, problema, evidencia="", correccion="", casos=None, por_que="") -> Hallazgo:
    return Hallazgo(gravedad, AP, problema, evidencia=evidencia, correccion=correccion, por_que=por_que,
                    casos=casos or [], tipo=tipo, base=BASE_CODIGO, origen="regla")


def comprobar(cr: Cronograma, doc: Documento | None) -> tuple[list[Hallazgo], list[str], list[str]]:
    """Devuelve (hallazgos, aciertos verificados (máx. 2), avisos)."""
    hall: list[Hallazgo] = []
    aciertos: list[str] = []
    avisos: list[str] = []
    acts = cr.actividades
    total = cr.total_declarado or (int(max(f.fin for f in acts if f.fin is not None)) if any(f.fin for f in acts) else None)

    if cr.sin_calcular:
        avisos.append(f"El archivo no tiene recalculados {plural(len(cr.sin_calcular), 'valor', 'valores')} de "
                      f"fórmulas (por ejemplo {', '.join(cr.sin_calcular[:3])}). Ábrelo en Excel y guárdalo para "
                      "que se calculen; esos valores no se evaluaron.")

    # (a) inicio ≤ fin, dentro del total, duración coherente
    for f in acts:
        if f.inicio is not None and f.fin is not None and f.inicio > f.fin:
            hall.append(_h("Importante", "Incoherencia", f"La actividad «{recortar(f.nombre, 70)}» termina antes de empezar.",
                           evidencia=f"{f.ref('inicio')} = {_fmt(f.inicio)}; {f.ref('fin')} = {_fmt(f.fin)}",
                           correccion="Corrige la semana de inicio o la semana final."))
        if cr.total_declarado and f.fin is not None and (f.fin > cr.total_declarado or (f.inicio or 1) < 1):
            hall.append(_h("Menor", "Incoherencia", f"La actividad «{recortar(f.nombre, 70)}» queda fuera de las "
                           f"{cr.total_declarado} semanas declaradas.",
                           evidencia=f"{f.ref('fin')} = {_fmt(f.fin)}; {cr.total_celda}",
                           correccion="Ajusta las semanas o el total declarado."))
        if f.duracion is not None and f.inicio is not None and f.fin is not None and f.inicio <= f.fin \
                and abs(f.fin - f.inicio + 1 - f.duracion) > 0.01:
            hall.append(_h("Importante", "Incoherencia", f"La duración de «{recortar(f.nombre, 60)}» no coincide con "
                           "sus semanas de inicio y fin.",
                           evidencia=f"{f.ref('duracion')} = {_fmt(f.duracion)}; inicio {_fmt(f.inicio)}, fin {_fmt(f.fin)}",
                           correccion="La duración debe ser fin − inicio + 1."))

    # (b) dependencias
    for f in acts:
        if not f.depende or f.depende in ("-", "—"):
            continue
        n = _numero(f.depende)
        previa = acts[int(n) - 1] if n is not None and 1 <= n <= len(acts) else max(
            (a for a in acts if a is not f), key=lambda a: _parecido(a.nombre, f.depende), default=None)
        if previa is None or (n is None and _parecido(previa.nombre, f.depende) < 0.6):
            continue
        if f.inicio is not None and previa.fin is not None and f.inicio <= previa.fin:
            hall.append(_h("Importante", "Incoherencia", f"«{recortar(f.nombre, 60)}» empieza antes de que termine la "
                           f"actividad de la que depende («{recortar(previa.nombre, 60)}»).",
                           evidencia=f"{f.ref('inicio')} = {_fmt(f.inicio)}; {previa.ref('fin')} = {_fmt(previa.fin)}; "
                                     f"{f.ref('depende')} = «{f.depende}»",
                           correccion="Mueve la actividad para que empiece después de su dependencia, o revisa la dependencia."))

    # (c) fórmulas con error
    if cr.errores_formula:
        hall.append(_h("Importante", "Incoherencia", f"Hay {plural(len(cr.errores_formula), 'celda', 'celdas')} con "
                       "fórmulas con error.", evidencia=", ".join(c for c, _ in cr.errores_formula[:6]),
                       casos=[f"{c}: {v}" for c, v in cr.errores_formula[:8]],
                       correccion="Corrige las referencias de esas fórmulas."))

    # (d) porcentajes por fase
    pct = [f for f in cr.fases if f.porcentaje is not None]
    if pct:
        suma = sum(f.porcentaje for f in pct)
        escala = 100 if suma > 1.5 else 1
        if abs(suma - escala) > 0.005 * escala:
            hall.append(_h("Menor", "Incoherencia", f"Los porcentajes por fase suman {suma / escala * 100:.1f} %, no 100 %.",
                           evidencia=", ".join(f"{f.ref('porcentaje')} = {_fmt(f.porcentaje)}" for f in pct),
                           correccion="Ajusta los pesos para que sumen 100 %."))

    # (e) estado frente a avance
    for f in acts:
        if f.avance is None or not f.estado:
            continue
        a = f.avance / 100 if f.avance > 1.0 else f.avance
        e = norm(f.estado)
        if (e.startswith("complet") and a < 0.999) or (e.startswith("pendiente") and a > 0.0):
            hall.append(_h("Menor", "Incoherencia", f"El estado «{f.estado}» de «{recortar(f.nombre, 60)}» no "
                           f"corresponde con su avance ({a * 100:.0f} %).",
                           evidencia=f"{f.ref('estado')} = «{f.estado}»; {f.ref('avance')} = {_fmt(f.avance)}",
                           correccion="Actualiza el estado o el avance."))

    # Hojas tipo Gantt: contraste de semanas con la hoja principal
    for otra in cr.otras_hojas:
        for g in otra:
            par = next((f for f in cr.filas if _parecido(f.nombre, g.nombre) >= 0.9), None)
            if par and g.inicio is not None and g.fin is not None and par.inicio is not None and \
                    (g.inicio, g.fin) != (par.inicio, par.fin):
                hall.append(_h("Menor", "Incoherencia", f"Las semanas de «{recortar(g.nombre, 60)}» no coinciden entre hojas.",
                               evidencia=f"{g.ref('inicio')}–{g.ref('fin')}: {_fmt(g.inicio)} a {_fmt(g.fin)}; "
                                         f"{par.ref('inicio')}–{par.ref('fin')}: {_fmt(par.inicio)} a {_fmt(par.fin)}",
                               correccion="Usa la misma fuente para ambas hojas."))

    # (h) sobrecarga semanal
    por_semana: dict[int, list[Fila]] = {}
    for f in acts:
        if f.inicio is not None and f.fin is not None and f.inicio <= f.fin and f.fin - f.inicio < 60:
            for s in range(int(f.inicio), int(f.fin) + 1):
                por_semana.setdefault(s, []).append(f)
    cargadas = sorted(s for s, l in por_semana.items() if len(l) > 3)
    if cargadas:
        hall.append(_h("Menor", "Sugerencia", f"En {plural(len(cargadas), 'semana', 'semanas')} hay más de 3 actividades "
                       "simultáneas, una carga alta para un proyecto individual.",
                       evidencia="Semanas " + ", ".join(str(s) for s in cargadas) + ": " +
                                 "; ".join(f"{f.ref()}" for f in por_semana[cargadas[0]][:5]),
                       correccion="Verifica si puedes escalonar alguna actividad."))

    if doc is not None:
        h2, ac = _contra_documento(cr, doc, total)
        hall += h2
        aciertos += ac
    return hall, aciertos[:2], avisos


def _contra_documento(cr: Cronograma, doc: Documento, total) -> tuple[list[Hallazgo], list[str]]:
    hall, aciertos = [], []
    texto = _texto_doc(doc)
    acts = cr.actividades

    # ---------- (f) número de sprints
    tabla_sprints = next((t for t in doc.tablas if t.filas and re.match(r"^sprint", norm(t.filas[0][0] or ""))), None)
    n_doc, cita_n = None, ""
    if tabla_sprints:
        nums = [int(_numero(f[0])) for f in tabla_sprints.filas[1:] if f and _numero(f[0]) is not None]
        if nums:
            n_doc = max(nums)
            cita_n = f"{tabla_sprints.titulo.split('.')[0] if tabla_sprints.titulo else 'Tabla de sprints'}: sprints {min(nums)} a {max(nums)}"
    if n_doc is None:
        m = re.search(r"\b(\d{1,2}|" + "|".join(NUMEROS) + r") sprints\b", texto)
        if m:
            n_doc = int(m.group(1)) if m.group(1).isdigit() else NUMEROS[m.group(1)]
            cita_n = _cita_doc(doc, re.escape(m.group(0)))
    n_cr, celda_n = None, ""
    if cr.sprints:
        n_cr, celda_n = max(n for n, *_ in cr.sprints), cr.sprints[-1][3]
    else:
        nums = sorted({s for f in acts for s in _sprints_de(f.sprint)})
        if nums:
            n_cr = max(nums)
            celda_n = next(f.ref("sprint") for f in acts if n_cr in _sprints_de(f.sprint))
    if n_doc and n_cr:
        if n_doc != n_cr:
            hall.append(_h("Importante", "Incoherencia", f"El documento plantea {n_doc} sprints y el cronograma {n_cr}.",
                           evidencia=f"{celda_n}; documento: {cita_n}", correccion="Unifica el número de sprints."))
        else:
            aciertos.append(f"Los {n_cr} sprints del cronograma coinciden con el documento ({cita_n}).")

    # ---------- (f) duración de cada sprint
    m = re.search(r"(\d|" + "|".join(NUMEROS) + r") semanas? (?:por|cada) sprint|sprints? (?:de|duran?) (\d|"
                  + "|".join(NUMEROS) + r") semanas?", texto)
    if m:
        palabra = m.group(1) or m.group(2)
        dur_doc = int(palabra) if palabra.isdigit() else NUMEROS[palabra]
        cita_d = _cita_doc(doc, re.escape(m.group(0)))
        spans = [(n, a, b, celda) for n, a, b, celda in cr.sprints]
        if not spans:  # a partir de las actividades de un solo sprint
            grupos: dict[int, list[Fila]] = {}
            for f in acts:
                s = _sprints_de(f.sprint)
                if len(s) == 1 and f.inicio is not None and f.fin is not None:
                    grupos.setdefault(s[0], []).append(f)
            spans = [(n, min(f.inicio for f in g), max(f.fin for f in g), g[0].ref("sprint")) for n, g in grupos.items()]
        distintos = [(n, a, b, c) for n, a, b, c in spans if abs((b - a + 1) - dur_doc) > 0.01]
        for n, a, b, c in distintos:
            hall.append(_h("Importante", "Incoherencia", f"El sprint {n} dura {_fmt(b - a + 1)} semanas en el cronograma, "
                           f"pero el documento dice {dur_doc} semanas por sprint.",
                           evidencia=f"{c} = semanas {_fmt(a)} a {_fmt(b)}; documento: {cita_d}",
                           correccion="Ajusta la duración del sprint o corrige el documento."))
        if spans and not distintos and len(aciertos) < 2:
            aciertos.append(f"Todos los sprints duran {dur_doc} semanas, como dice el documento.")

    # ---------- (f) semanas totales
    m = re.search(r"(?:cronograma|proyecto|plan)[^.]{0,80}?\ben (\d{1,2}) semanas", texto)
    if m and total:
        tot_doc = int(m.group(1))
        cita_t = _cita_doc(doc, re.escape(m.group(0)[-30:]))
        if tot_doc != total:
            hall.append(_h("Importante", "Incoherencia", f"El documento habla de {tot_doc} semanas y el cronograma de {total}.",
                           evidencia=f"{cr.total_celda or 'semana final máxima'} = {total}; documento: {cita_t}",
                           correccion="Unifica la duración total."))
        elif len(aciertos) < 2:
            aciertos.append(f"La duración total ({total} semanas) coincide con el documento.")

    # ---------- (f) meta de respuestas
    m_doc = re.search(r"\b(\d{2,5}) respuestas\b", texto)
    m_cr = next(((f, re.search(r"\b(\d{2,5}) respuestas\b", norm(f.nombre))) for f in acts
                 if re.search(r"\b(\d{2,5}) respuestas\b", norm(f.nombre))), None)
    if m_doc and m_cr and m_doc.group(1) != m_cr[1].group(1):
        hall.append(_h("Importante", "Incoherencia", f"La meta de respuestas del cronograma ({m_cr[1].group(1)}) no "
                       f"coincide con la del documento ({m_doc.group(1)}).",
                       evidencia=f"{m_cr[0].ref()} = «{m_cr[0].nombre}»; documento: "
                                 f"{_cita_doc(doc, re.escape(m_doc.group(0)))}",
                       correccion="Unifica la meta."))

    # ---------- (f) requisitos RF-xx y su sprint
    backlog = next((t for t in doc.tablas if t.filas and re.match(r"^id$", norm(t.filas[0][0] or ""))
                    and any(re.match(r"^rf-?\d", norm(f[0] or "")) for f in t.filas[1:])), None)
    if backlog:
        i_sp = next((j for j, c in enumerate(backlog.filas[0]) if re.match(r"^sprint", norm(c))), None)
        rf_cr: dict[int, list[Fila]] = {}
        for f in acts:
            for n in _rf(f.nombre):
                rf_cr.setdefault(n, []).append(f)
        faltan = []
        for k, fila in enumerate(backlog.filas[1:], start=2):
            ns = _rf(fila[0])
            if not ns:
                continue
            n = ns[0]
            if n not in rf_cr:
                faltan.append(fila[0])
                continue
            if i_sp is not None and i_sp < len(fila):
                sp_doc = _sprints_de(fila[i_sp])
                sp_cr = sorted({s for f in rf_cr[n] for s in _sprints_de(f.sprint)})
                if sp_doc and sp_cr and not set(sp_doc) & set(sp_cr):
                    hall.append(_h("Importante", "Incoherencia", f"{fila[0]} está en el sprint {fila[i_sp]} del documento, "
                                   f"pero en el cronograma aparece en el sprint {', '.join(map(str, sp_cr))}.",
                                   evidencia=f"{rf_cr[n][0].ref('sprint')} = «{rf_cr[n][0].sprint}»; documento: "
                                             f"{backlog.titulo.split('.')[0]}, fila {k} («{fila[0]}», sprint {fila[i_sp]})",
                                   correccion="Unifica el sprint del requisito."))
        if faltan:
            hall.append(_h("Menor", "Sugerencia", f"Verificar: {plural(len(faltan), 'requisito', 'requisitos')} del "
                           "documento no aparecen en ninguna actividad del cronograma.",
                           evidencia=f"Se buscó en las {len(acts)} actividades; {backlog.titulo.split('.')[0]}",
                           casos=faltan, correccion="Agrega la actividad que construye esos requisitos o menciónalos."))

    # ---------- (f) tabla de cronograma del documento frente al .xlsx
    if cr.origen == "xlsx":
        en_doc = desde_documento(doc)
        if en_doc:
            for d in en_doc.actividades:
                par = max(acts, key=lambda a: _parecido(a.nombre, d.nombre), default=None)
                if par is None or _parecido(par.nombre, d.nombre) < 0.75:
                    continue
                if None not in (d.inicio, d.fin, par.inicio, par.fin) and (d.inicio, d.fin) != (par.inicio, par.fin):
                    hall.append(_h("Importante", "Incoherencia", f"«{recortar(d.nombre, 60)}» tiene semanas distintas "
                                   "en el documento y en el cronograma.",
                                   evidencia=f"{par.ref('inicio')}–{par.ref('fin')}: {_fmt(par.inicio)} a {_fmt(par.fin)}; "
                                             f"documento: {d.ref()} ({_fmt(d.inicio)} a {_fmt(d.fin)})",
                                   correccion="Unifica las semanas en ambos."))

    # ---------- (g) cobertura de objetivos específicos y fases del procedimiento (solo «Verificar»)
    stems_acts = set().union(*(_stems(f.nombre + " " + f.fase) for f in cr.filas)) if cr.filas else set()
    sin_cubrir = []
    obj = doc.seccion("objetivos")
    if obj:
        modo = None
        for p in obj.parrafos:
            t = norm(p.texto)
            if "objetivos especificos" in t and len(t) < 40:
                modo = "e"; continue
            if modo == "e" and len(p.texto.split()) > 5 and not (_stems(p.texto) & stems_acts):
                sin_cubrir.append(f"Objetivo: {recortar(p.texto.lstrip('•-– '), 90)}")
    met = doc.seccion("met_investigacion")
    if met:
        for m in re.finditer(r"(fase \d+[.:][^.]{5,140})", norm(met.texto)):
            frase = m.group(1)
            if not (_stems(frase) & stems_acts):
                sin_cubrir.append(f"Procedimiento: {_cita_doc(doc, re.escape(frase[:40])) or frase}")
    if sin_cubrir:
        hall.append(_h("Menor", "Sugerencia", "Verificar: no encontré una actividad del cronograma claramente "
                       "relacionada con algunos objetivos o fases del documento (comprobación por palabras clave).",
                       evidencia=f"Se compararon con las {len(cr.filas)} filas del cronograma",
                       casos=sin_cubrir[:6], correccion="Revisa si alguna actividad los cubre con otro nombre; si no, agrégala."))

    # ---------- (i) actividades que el documento no menciona (solo «Verificar»)
    from .modelos import SECCIONES_PROPIAS
    propio = norm(" ".join(s.texto + " " + " ".join(" ".join(f) for t in s.tablas for f in t.filas)
                           for s in doc.secciones if s.clave in SECCIONES_PROPIAS + ("planteamiento", "justificacion")))
    stems_doc = _stems(propio)
    nuevas = []
    for f in acts:
        st = _stems(f.nombre)
        if len(st) >= 2 and len(st & stems_doc) / len(st) < 0.5:
            nuevas.append(f"{f.ref()}: {recortar(f.nombre, 90)}")
    if nuevas:
        hall.append(_h("Menor", "Sugerencia", f"Verificar: {plural(len(nuevas), 'actividad', 'actividades')} del "
                       "cronograma no se mencionan en el documento. Puede ser una propuesta válida; si la conservas, "
                       "descríbela en la metodología.", evidencia=nuevas[0], casos=nuevas[:6],
                       correccion="Menciona la actividad en la metodología o quítala del cronograma."))
    return hall, aciertos


# ===================================================================== punto de entrada
def revisar_cronograma(doc: Documento, ruta_xlsx: str | None = None) -> dict:
    """Resultado de la revisión del cronograma (no afecta el estado general del documento)."""
    if ruta_xlsx:
        try:
            cr = leer_xlsx(ruta_xlsx)
        except Exception as e:  # archivo dañado o que no es Excel
            return {"estado": "no_interpretable", "archivo": Path(ruta_xlsx).name, "hallazgos": [], "aciertos": [],
                    "avisos": [f"No pude abrir el cronograma ({type(e).__name__})."], "cronograma": None}
    else:
        cr = desde_documento(doc)
        if cr is None:
            return {"estado": "no_adjunto", "hallazgos": [], "aciertos": [], "avisos": [], "cronograma": None}
    if not cr.interpretable:
        return {"estado": "no_interpretable", "archivo": cr.archivo, "origen": cr.origen, "hallazgos": [],
                "aciertos": [], "avisos": ["No pude interpretar el formato del cronograma (no identifiqué las columnas "
                                           "de actividad y de semanas), así que no hice ninguna afirmación sobre él."],
                "cronograma": cr}
    hall, aciertos, avisos = comprobar(cr, doc)
    return {"estado": "revisado", "archivo": cr.archivo, "origen": cr.origen, "hallazgos": hall,
            "aciertos": aciertos, "avisos": avisos, "cronograma": cr,
            "actividades": len(cr.actividades), "fases": len(cr.fases)}


# ===================================================================== revisión con IA (opcional)
SISTEMA_CRONOGRAMA = """Eres un revisor de planificación de proyectos de investigación con componente tecnológico.
Revisas SOLO el cronograma de un estudiante frente a su documento. Respondes en español, dirigido al estudiante (tú).

Solo puedes opinar sobre:
- coherencia entre el cronograma y la metodología (¿el orden de actividades respeta el procedimiento del documento?,
  ¿las pruebas y la validación ocurren antes de aplicar el instrumento?);
- realismo de las duraciones;
- vacíos de planificación evidentes.

Reglas obligatorias:
- La rúbrica del docente NO evalúa el cronograma. Nunca digas que algo «incumple la rúbrica».
  Tipos permitidos: «Incoherencia», «Rigor metodológico», «Sugerencia».
- Gravedad: nunca Crítico. «Importante» SOLO para una contradicción numérica entre el cronograma y el documento
  (por ejemplo, el documento dice 4 sprints de 2 semanas y el cronograma muestra otra cosa), citando la celda y el
  pasaje exacto del documento. Todo lo demás es «Menor».
- `celda` es UNA coordenada tal como aparece en el cronograma (por ejemplo 'Cronograma de actividades'!B6, la celda
  del nombre de la actividad que aparece entre corchetes al inicio de cada línea, o 'Cronograma de actividades'!C6
  para su semana de inicio) y `contenido_celda` es SOLO el contenido de esa celda (por ejemplo el nombre de la
  actividad o el número «5»), no la línea completa. Si citas el documento, `cita_documento` debe ser una cita
  textual exacta (5 a 25 palabras); si no lo citas, déjala vacía.
- Prohibido afirmar que algo «no está» o «falta» en el cronograma: esa comprobación la hace el programa.
- No critiques las semanas de fases futuras como inventadas si el cronograma o el documento las declaran como
  estimación. No inventes fechas, responsables, presupuestos ni cifras que no estén en el archivo.
- Ya se comprobaron en código: inicio ≤ fin, duraciones, dependencias, errores de fórmula, porcentajes, estados,
  número y duración de sprints, semanas totales, requisitos RF y sobrecarga semanal. No los repitas.
- No elogies por defecto: en `aciertos` pon como máximo 2, solo si los verificas con una celda.
- Máximo 6 hallazgos. Si el cronograma no tiene problemas adicionales, devuelve la lista vacía."""

ESQUEMA_CRONOGRAMA = {
    "type": "object",
    "properties": {
        "hallazgos": {"type": "array", "items": {"type": "object", "properties": {
            "tipo": {"type": "string", "enum": ["Incoherencia", "Rigor metodológico", "Sugerencia"]},
            "gravedad": {"type": "string", "enum": ["Importante", "Menor"]},
            "celda": {"type": "string"},
            "contenido_celda": {"type": "string"},
            "cita_documento": {"type": "string"},
            "problema": {"type": "string"},
            "recomendacion": {"type": "string"}},
            "required": ["tipo", "gravedad", "celda", "contenido_celda", "cita_documento", "problema", "recomendacion"]}},
        "aciertos": {"type": "array", "items": {"type": "object", "properties": {
            "texto": {"type": "string"}, "celda": {"type": "string"}, "contenido_celda": {"type": "string"}},
            "required": ["texto", "celda", "contenido_celda"]}}},
    "required": ["hallazgos", "aciertos"]}

RE_AUSENCIA = (r"\b(no (aparece|esta|figura|incluye|contempla|hay|tiene|se incluye|se contempla|se planifica)|"
               r"falta|faltan|carece|sin una? )")


def _celda_valida(cr: Cronograma, celda: str, contenido: str) -> str | None:
    """Si la coordenada existe y su contenido coincide con lo que dice la IA, devuelve la evidencia con el contenido
    REAL de la celda (no el texto de la IA). Si no, None."""
    clave = _clave(celda)
    real, coord = cr.contenido.get(clave), celda.strip()
    if real is None:  # la IA pudo omitir las comillas o el nombre de la hoja
        sufijo = re.sub(r"^.*!", "", clave)
        candidatos = [(k, v) for k, v in cr.contenido.items() if k.endswith("!" + sufijo) or k == sufijo]
        if len(candidatos) == 1:
            real = candidatos[0][1]
    if real is None:
        return None
    a, b = norm(str(real)).strip(), norm(str(contenido or "")).strip().strip("«»\"'")
    if not b or not a:
        return None
    na, nb = _numero(real), _numero(contenido)
    if (na is not None and nb is not None and abs(na - nb) < 1e-6) or b in a or (len(a) >= 12 and a in b) \
            or difflib.SequenceMatcher(None, a, b).ratio() >= 0.85:
        return f"{coord}: «{real}»"
    # La IA citó una celda de la fila pero copió la línea entera: se acepta si el nombre de esa actividad y el valor
    # real de la celda están en lo que citó, y se muestra la celda del nombre con su contenido real.
    fila = next((f for f in cr.filas if any(_clave(c) == clave for c in f.celdas.values())), None)
    if fila and norm(fila.nombre)[:30] in b and re.search(r"(?<![\w.])" + re.escape(a) + r"(?![\w.])", b):
        return f"{fila.ref()}: «{fila.nombre}»; {coord}: «{real}»"
    return None


def revisar_con_ia(resultado: dict, doc: Documento, refs: list[str], proveedor: str, llamar=None) -> None:
    """Revisión del cronograma con IA, con controles en código y segunda revisión. Modifica `resultado`."""
    from . import ia, proveedores
    cr = resultado.get("cronograma")
    if resultado.get("estado") != "revisado" or cr is None or not proveedor:
        return
    llamar = llamar or proveedores.llamada_estructurada
    mensaje = (cr.texto_para_ia() + "\n\nHALLAZGOS YA COMPROBADOS EN CÓDIGO (no los repitas):\n" +
               "\n".join(f"- {h.problema} ({h.evidencia})" for h in resultado["hallazgos"]) +
               "\n\nDOCUMENTO DEL PROYECTO:\n" + ia.documento_completo(doc, refs))
    try:
        salida = llamar(proveedor, SISTEMA_CRONOGRAMA, mensaje, ESQUEMA_CRONOGRAMA)
    except ia.ErrorAPI as e:
        ia.log.warning("Revisión del cronograma con IA no disponible: %s", e)
        resultado["avisos"].append("La revisión del cronograma con IA no se pudo completar; "
                                   "se muestran las comprobaciones automáticas.")
        return
    palabras_doc = " ".join(ia._palabras(ia.texto_del_documento(doc, refs)))
    ngramas_doc = ia._ngramas(palabras_doc.split())
    descartados = resultado.setdefault("descartadas", [])
    nuevos: list[Hallazgo] = []
    for h in (salida or {}).get("hallazgos", []) or []:
        if not isinstance(h, dict) or not str(h.get("problema", "")).strip():
            continue
        problema = str(h["problema"]).strip()
        celda, contenido = str(h.get("celda", "") or ""), str(h.get("contenido_celda", "") or "")
        cita = str(h.get("cita_documento", "") or "").strip().strip("«»\"“”'")
        if re.search(RE_AUSENCIA, norm(problema)):
            descartados.append(f"{problema} Motivo: afirmaba una ausencia que el programa no comprobó.")
            continue
        evid_celda = _celda_valida(cr, celda, contenido)
        if not evid_celda:
            descartados.append(f"{problema} Motivo: la celda citada no existe o su contenido no coincide.")
            continue
        cita_ok = bool(cita) and ia.evidencia_en_documento(cita, ngramas_doc, palabras_doc) is True
        if cita and not cita_ok:
            descartados.append(f"{problema} Motivo: la cita del documento no existe en el documento.")
            continue
        if any(_parecido(problema, x.problema) >= 0.6 for x in resultado["hallazgos"] + nuevos):
            continue
        tipo = h.get("tipo") if h.get("tipo") in ("Incoherencia", "Rigor metodológico", "Sugerencia") else "Sugerencia"
        grav = "Importante" if (h.get("gravedad") == "Importante" and cita_ok and re.search(r"\d", problema)
                                and tipo == "Incoherencia") else "Menor"
        evid = evid_celda + (f"; documento: «{cita}»" if cita else "")
        nuevos.append(Hallazgo(grav, AP, problema, evidencia=evid, correccion=str(h.get("recomendacion", "") or ""),
                               tipo=tipo, base="Criterio de la IA", origen="ia"))
    nuevos = nuevos[:6]
    for a in (salida or {}).get("aciertos", []) or []:
        if len(resultado["aciertos"]) >= 2:
            break
        if isinstance(a, dict) and _celda_valida(cr, str(a.get("celda", "")), str(a.get("contenido_celda", ""))) \
                and not re.search(ia.VALORACIONES, norm(str(a.get("texto", "")))):
            resultado["aciertos"].append(f"{str(a.get('texto', '')).strip()} ({a.get('celda')})")
    quitar = _auditar(nuevos, cr, doc, refs, proveedor, llamar, palabras_doc, ngramas_doc, descartados) if nuevos else set()
    resultado["hallazgos"] += [h for h in nuevos if id(h) not in quitar]
    resultado["usado_ia"] = True


def _auditar(nuevos, cr, doc, refs, proveedor, llamar, palabras_doc, ngramas_doc, descartados) -> set:
    """Segunda revisión: solo puede bajar la gravedad o descartar con una cita real (del documento o de una celda)."""
    import json
    from . import ia
    lista = [{"id": i, "gravedad": h.gravedad, "tipo": h.tipo, "apartado": AP, "problema": h.problema,
              "evidencia": h.evidencia, "correccion": h.correccion} for i, h in enumerate(nuevos)]
    sistema = ia.SISTEMA_AUDITOR + ("\n\nEstos hallazgos son sobre el CRONOGRAMA. La rúbrica no evalúa el cronograma: "
                                    "nada puede ser Crítico, y solo es Importante una contradicción numérica entre "
                                    "cronograma y documento. Para descartar puedes citar el documento o el contenido "
                                    "exacto de una celda del cronograma.")
    mensaje = ("HALLAZGOS DEL REVISOR:\n" + json.dumps(lista, ensure_ascii=False) +
               "\n\n" + cr.texto_para_ia() + "\n\nDOCUMENTO COMPLETO:\n" + ia.documento_completo(doc, refs))
    try:
        salida = llamar(proveedor, sistema, mensaje, ia.ESQUEMA_AUDITORIA)
    except ia.ErrorAPI as e:
        ia.log.warning("Auditoría del cronograma no disponible: %s", e)
        return set()
    contenidos = [norm(v) for v in cr.contenido.values()]
    quitar: set = set()
    for r in (salida or {}).get("revision", []) or []:
        try:
            h = nuevos[int(r.get("id"))]
        except (TypeError, ValueError, IndexError, AttributeError):
            continue
        motivo = str(r.get("motivo", "") or "").strip()
        try:
            dup = int(r.get("duplicado_de", -1))
        except (TypeError, ValueError):
            dup = -1
        if 0 <= dup < len(nuevos) and nuevos[dup] is not h and id(nuevos[dup]) not in quitar:
            quitar.add(id(h))
            continue
        if r.get("decision") == "descartar":
            cita = str(r.get("cita", "") or "")
            prueba = ia.evidencia_en_documento(cita, ngramas_doc, palabras_doc) is True or \
                (len(norm(cita)) >= 8 and any(norm(cita) in c for c in contenidos))
            if prueba:
                quitar.add(id(h))
                descartados.append(f"{h.problema} Motivo (segunda revisión): {motivo}")
                continue
        if r.get("decision") in ("bajar", "descartar") and h.gravedad == "Importante":
            h.notas.append(f"Gravedad ajustada de Importante a Menor: segunda revisión: {motivo}")
            h.gravedad = "Menor"
    return quitar
