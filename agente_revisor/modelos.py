"""Estructuras de datos que comparten todos los módulos del agente."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field


def norm(texto: str) -> str:
    """Minúsculas, sin tildes y con espacios simples. Sirve para comparar textos."""
    t = unicodedata.normalize("NFD", texto or "")
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", t.lower()).strip()


def contar_palabras(texto: str) -> int:
    return len((texto or "").split())


@dataclass
class Parrafo:
    texto: str
    estilo: str = ""
    lista: bool = False
    x0: float | None = None  # sangría en PDF


@dataclass
class Tabla:
    numero: int | None
    titulo: str
    filas: list[list[str]]
    seccion: str | None = None  # clave de la sección donde está

    @property
    def palabras(self) -> int:
        return sum(contar_palabras(c) for f in self.filas for c in f)


@dataclass
class Seccion:
    titulo: str
    clave: str | None
    parrafos: list[Parrafo] = field(default_factory=list)
    tablas: list[Tabla] = field(default_factory=list)

    @property
    def texto(self) -> str:
        return "\n".join(p.texto for p in self.parrafos if p.texto.strip())

    @property
    def palabras(self) -> int:
        return contar_palabras(self.texto)

    @property
    def palabras_tablas(self) -> int:
        return sum(t.palabras for t in self.tablas)


@dataclass
class Documento:
    archivo: str
    titulo: str | None
    secciones: list[Seccion]
    portada: list[str] = field(default_factory=list)
    captions: list[tuple[str, int, str]] = field(default_factory=list)  # (Tabla|Figura, n, texto)
    avisos: list[str] = field(default_factory=list)
    formato: str = "docx"

    def seccion(self, clave: str) -> Seccion | None:
        for s in self.secciones:
            if s.clave == clave:
                return s
        return None

    @property
    def tablas(self) -> list[Tabla]:
        return [t for s in self.secciones for t in s.tablas]

    @property
    def texto_completo(self) -> str:
        return "\n\n".join(f"{s.titulo}\n{s.texto}" for s in self.secciones)


@dataclass
class Hallazgo:
    gravedad: str  # Crítico | Importante | Menor
    apartado: str
    problema: str
    donde: str = ""
    evidencia: str = ""
    por_que: str = ""
    correccion: str = ""
    origen: str = "regla"  # regla | ia
    casos: list[str] = field(default_factory=list)  # ejemplos cuando se agrupan observaciones iguales
    evidencia_ok: bool | None = None  # None: no se comprobó; False: la cita no aparece en el documento
    tipo: str = ""        # Incumple la rúbrica | Debilidad metodológica | Sugerencia de mejora
    criterio: str = ""    # criterio de la rúbrica que se incumple
    base: str = ""        # Texto del documento | Ausencia en el documento | Conocimiento externo
    notas: list[str] = field(default_factory=list)  # controles que aplicó el código
    eslabon: str = ""     # eslabón de la cadena metodológica al que afecta (para la tabla de coherencia)


@dataclass
class Cumplimiento:
    apartado: str
    clave: str
    palabras: int | None
    palabras_tablas: int | None
    rango: tuple[int, int] | None
    estado: str  # Cumple | Parcial | No cumple
    observacion: str = ""


@dataclass
class Resultado:
    documento: Documento
    cumplimiento: list[Cumplimiento] = field(default_factory=list)
    hallazgos: list[Hallazgo] = field(default_factory=list)
    coherencia: list[dict] = field(default_factory=list)
    preguntas: list[str] = field(default_factory=list)
    fortalezas: list[str] = field(default_factory=list)
    descartadas: list[str] = field(default_factory=list)  # observaciones descartadas tras comprobarlas
    auditado: bool = False  # los hallazgos de la IA pasaron por la segunda revisión (auditor)
    # Revisión del cronograma (opcional, aparte): {"estado": "no_adjunto" | "no_interpretable" | "revisado", ...}
    cronograma: dict = field(default_factory=lambda: {"estado": "no_adjunto", "hallazgos": [], "aciertos": [],
                                                      "avisos": []})
    tareas: list[str] = field(default_factory=list)
    resumen: str = ""
    referencias: dict = field(default_factory=dict)
    usado_ia: bool = False
    motor: str = ""  # solo para el registro interno; no se muestra
    avisos: list[str] = field(default_factory=list)

    ORDEN = {"Crítico": 0, "Importante": 1, "Menor": 2}

    def hallazgos_ordenados(self) -> list[Hallazgo]:
        return sorted(self.hallazgos, key=lambda h: self.ORDEN.get(h.gravedad, 3))


def recortar(texto: str, n: int = 90) -> str:
    """Recorta en el último espacio antes de n caracteres y agrega «…»."""
    t = re.sub(r"\s+", " ", texto or "").strip()
    if len(t) <= n:
        return t
    corte = t.rfind(" ", 0, n)
    return t[: corte if corte > n // 2 else n].rstrip(" ,;:(.") + "…"


def plural(n: int, singular: str, plural_: str | None = None) -> str:
    return f"{n} {singular if n == 1 else (plural_ or singular + 's')}"


def resumen_gravedad(n: dict) -> str:
    return (f"{plural(n.get('Crítico', 0), 'crítico')}, {plural(n.get('Importante', 0), 'importante')}, "
            f"{plural(n.get('Menor', 0), 'menor', 'menores')}")



# Observaciones repetidas que se agrupan en una sola: (patrón del problema, texto en plural, de dónde sale cada caso).
_GRUPOS = [
    (r"^Hay una cita en el texto que no aparece", "{n} citas del texto no aparecen en la lista de referencias (revisión heurística).", "evidencia"),
    (r"^Una referencia de la lista no se encuentra citada", "{n} referencias de la lista no se encuentran citadas en el texto (revisión heurística).", "evidencia"),
    (r"^Fuente de más de (\d+) años", "{n} fuentes tienen más de {g1} años.", "evidencia"),
    (r"^Referencia sin fecha", "{n} referencias no tienen fecha (s. f.).", "evidencia"),
    (r"^Artículo de revista sin DOI", "{n} artículos de revista no tienen DOI ni enlace.", "evidencia"),
    (r"^El DOI no se encontró en Crossref", "{n} DOI no se encontraron en Crossref: pueden estar mal escritos.", "evidencia"),
    (r"^Verifica el DOI: Crossref registra", "Verifica {n} DOI: Crossref registra títulos distintos a los de la referencia.", "evidencia"),
    (r"^No se identificó «([^»]+)»", "No se identificaron estos elementos: {lista}.", "g1"),
    (r"^Fila \d+ de la matriz sin «([^»]+)»", "{n} celdas de la matriz de operacionalización están vacías.", "problema"),
    (r"^La variable «([^»]+)» no aparece en la matriz", "{n} variables no aparecen en la matriz de operacionalización.", "g1"),
    (r"^(Tabla|Figura) \d+ no se menciona en el texto", "{n} tablas o figuras no se mencionan en el texto.", "problema"),
]


def agrupar_hallazgos(hallazgos: list[Hallazgo]) -> list[Hallazgo]:
    """Une observaciones del mismo tipo y apartado (por ejemplo, varias fuentes antiguas) en una sola."""
    grupos: dict[tuple, list[tuple[Hallazgo, re.Match]]] = {}
    salida: list = []
    for h in hallazgos:
        for i, (rx, _, _) in enumerate(_GRUPOS):
            m = re.match(rx, h.problema)
            if m and h.origen == "regla":
                clave = (i, h.apartado, h.gravedad)
                if clave not in grupos:
                    grupos[clave] = []
                    salida.append(clave)
                grupos[clave].append((h, m))
                break
        else:
            salida.append(h)
    final = []
    for item in salida:
        if isinstance(item, Hallazgo):
            final.append(item)
            continue
        miembros = grupos[item]
        if len(miembros) == 1:
            final.append(miembros[0][0])
            continue
        _, plantilla, origen_caso = _GRUPOS[item[0]]
        h0, m0 = miembros[0]
        casos = [(h.evidencia if origen_caso == "evidencia" else m.group(1) if origen_caso == "g1" else h.problema)
                 for h, m in miembros]
        texto = plantilla.format(n=len(miembros), g1=m0.group(1) if m0.groups() else "", lista="; ".join(casos))
        dondes = {h.donde for h, _ in miembros}
        final.append(Hallazgo(h0.gravedad, h0.apartado, texto, donde=dondes.pop() if len(dondes) == 1 else "",
                              por_que=h0.por_que, correccion=h0.correccion, origen="regla",
                              casos=[] if origen_caso == "g1" and "{lista}" in plantilla else casos))
    return final


_HEURISTICAS = ("No se identificó", "No se identificaron", "heurística", "no empieza con verbo", "no permite verificar",
                "casi no tiene citas", "no aparece en la matriz", "no aparecen en la matriz", "objetivos específicos y",
                "muestreo", "no se menciona en el texto", "no se mencionan en el texto",
)  # «estrategia de búsqueda» y «término experimental» son reglas exactas: la IA no las puede descartar


def es_heuristica(h: Hallazgo) -> bool:
    """Alertas automáticas basadas en palabras clave: la IA puede confirmarlas o descartarlas leyendo el texto."""
    return h.origen == "regla" and any(x in h.problema for x in _HEURISTICAS)


ESLABONES = ["Título → problema", "Problema → pregunta", "Pregunta → objetivos", "Objetivos → variables",
             "Variables → indicadores", "Indicadores → instrumentos", "Enfoque y diseño → técnicas"]
SECCIONES_PROPIAS = ("objetivos", "alcance", "variables", "operacionalizacion", "met_investigacion", "met_desarrollo")


def _frase(texto: str, inicio: int, fin: int, n: int = 320) -> str:
    """La frase completa que contiene [inicio, fin), sin cortarla a media palabra."""
    a = max(texto.rfind(". ", 0, inicio) + 2, 0) if texto.rfind(". ", 0, inicio) >= 0 else 0
    b = texto.find(". ", fin)
    b = len(texto) if b < 0 else b + 1
    frase = texto[a:b].strip()
    return frase if len(frase) <= n else recortar(frase, n)


def localizar(doc, patron_norm: str, claves=None) -> str:
    """Busca un patrón (sobre texto normalizado) y devuelve el texto ORIGINAL con su ubicación."""
    for s in doc.secciones:
        if claves and s.clave not in claves:
            continue
        for p in s.parrafos:
            t = re.sub(r"\s+", " ", p.texto).strip()
            m = re.search(patron_norm, norm(t))
            if m:
                # norm() conserva la longitud del texto (solo quita tildes y pasa a minúsculas), así que la
                # posición sirve para recuperar la frase original, con mayúsculas y tildes.
                return f"{s.titulo}: «{_frase(t, m.start(), m.end())}»"
        for t in s.tablas:
            cab = t.filas[0] if t.filas else []
            for f in t.filas[1:]:
                for i, c in enumerate(f):
                    m = re.search(patron_norm, norm(c))
                    if m:
                        col = f" (columna «{cab[i]}»)" if i < len(cab) and cab[i] else ""
                        nombre = (t.titulo.split(".")[0] if t.titulo else f"Tabla de «{s.titulo}»") or "Tabla"
                        return f"{nombre}, fila «{recortar(f[0], 60)}»{col}: «{recortar(re.sub(chr(10), ' ', c), 150)}»"
    return ""
