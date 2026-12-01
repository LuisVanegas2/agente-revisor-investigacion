"""Genera el informe para el estudiante en HTML, Word y Markdown.

Orden del informe: veredicto y resumen → lo que está bien → cumplimiento por apartado → lo que debe corregir
(por prioridad) → coherencia metodológica → referencias → plan de acción → preguntas para el estudiante.
"""
from __future__ import annotations

import html
from datetime import date

from .modelos import Hallazgo, Resultado, plural

MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre")
ESTADO_DOI = {"verificado": "verificados", "titulo_distinto": "con título distinto", "no_encontrado": "no encontrados",
              "sin_red": "sin verificar (sin conexión)"}
ICONO = {"Cumple": "✅", "Parcial": "🟡", "No cumple": "❌"}
ICONO_COH = {"Coherente": "✅", "Parcial": "🟡", "Se rompe": "❌"}
PRIORIDAD = {  # gravedad -> (prioridad, explicación)
    "Crítico": ("Prioridad alta", "Incumple un criterio de la rúbrica: corrígelo antes de la entrega."),
    "Importante": ("Prioridad media", "Debilidad metodológica real: conviene corregirla, aunque la rúbrica no la exija de forma explícita."),
    "Menor": ("Prioridad baja", "Sugerencias de mejora, forma y puntos por verificar."),
}
ORIGEN = {"ia": "Análisis metodológico", "regla": "Verificación automática"}
NOTA_FINAL = ("Este informe es una guía de mejora y no una calificación. La valoración general la calcula el programa "
              "a partir de la rúbrica; cada observación indica su tipo y su evidencia. Solo es de prioridad alta lo que "
              "incumple la rúbrica. Las verificaciones por palabras clave pueden fallar: confírmalas leyendo el texto. "
              "La valoración final corresponde al docente.")


# ----------------------------------------------------------------- utilidades
def _fecha() -> str:
    hoy = date.today()
    return f"{hoy.day} de {MESES[hoy.month - 1]} de {hoy.year}"


def _rango(c) -> str:
    return f"{c.rango[0]}–{c.rango[1]}" if c.rango else "—"


def _palabras(c) -> str:
    if c.palabras is None:
        return "—"
    return f"{c.palabras}" + (f" (+{c.palabras_tablas} en tablas)" if c.palabras_tablas else "")


def _asignatura() -> str:
    try:
        from .config import cargar_rubrica
        return cargar_rubrica().get("asignatura", "")
    except Exception:
        return ""


def vista(res: Resultado) -> dict:
    """Datos comunes a los tres formatos: conteos, veredicto y metadatos."""
    ap = {e: sum(1 for c in res.cumplimiento if c.estado == e) for e in ("Cumple", "Parcial", "No cumple")}
    hs = res.hallazgos_ordenados()
    g = {k: sum(1 for h in hs if h.gravedad == k) for k in PRIORIDAD}
    # El veredicto lo calcula el código a partir de la rúbrica, no lo escribe la IA.
    if ap["No cumple"] or g["Crítico"]:
        faltan = ap["No cumple"] + g["Crítico"]
        veredicto = ("rojo", "Aún no cumple la rúbrica",
                     f"Hay {plural(faltan, 'punto', 'puntos')} de la rúbrica sin cumplir: corrígelos antes de la entrega.")
    elif ap["Parcial"]:
        veredicto = ("ambar", "Cumple parcialmente la rúbrica",
                     f"{plural(ap['Parcial'], 'apartado cumple', 'apartados cumplen')} solo en parte. Completa esos "
                     "puntos y revisa las debilidades señaladas.")
    elif g["Importante"]:
        veredicto = ("verde", "Cumple la rúbrica, con puntos metodológicos por mejorar",
                     "Los apartados exigidos están completos. Las observaciones de prioridad media fortalecen la "
                     "metodología, aunque la rúbrica no las exija de forma explícita.")
    else:
        veredicto = ("verde", "Cumple la rúbrica",
                     "Los apartados exigidos están completos; quedan solo sugerencias de mejora.")
    d = res.documento
    return {
        "titulo": d.titulo or d.archivo, "archivo": d.archivo, "fecha": _fecha(), "asignatura": _asignatura(),
        "tipo": ("Verificación automática + análisis metodológico con IA" +
                 (" + segunda revisión" if res.auditado else "")) if res.usado_ia else "Verificación automática",
        "ap": ap, "g": g, "total_ap": len(res.cumplimiento), "veredicto": veredicto, "hallazgos": hs,
    }


def _etiqueta_evidencia(h: Hallazgo) -> str:
    if h.evidencia_ok is True:
        return "Evidencia (cita verificada en el documento)"
    if h.evidencia_ok is False:
        return "Evidencia (cita no localizada textualmente: compruébala)"
    return "Evidencia"


def _detalles(h: Hallazgo) -> list[tuple[str, str]]:
    tipo = h.tipo + (f" — criterio: {h.criterio}" if h.tipo == "Incumple la rúbrica" and h.criterio else "")
    filas = [("Tipo", tipo), ("Dónde", h.donde), (_etiqueta_evidencia(h), h.evidencia),
             ("Por qué importa", h.por_que), ("Cómo corregirlo", h.correccion)]
    if h.notas:
        filas.append(("Control del revisor", " ".join(h.notas)))
    return [(etq, v) for etq, v in filas if v]


def _nota_descartadas(res: Resultado) -> str:
    n = len(res.descartadas)
    return (f"{plural(n, 'observación se descartó', 'observaciones se descartaron')} al comprobarlas contra el "
            "documento (ver el motivo de cada una).") if n else ""


def _resumen_referencias(r: dict) -> list[str]:
    if not r:
        return []
    L = [f"{plural(r.get('total', 0), 'referencia')} en la lista y "
         f"{plural(r.get('citas_distintas', 0), 'cita distinta', 'citas distintas')} en el texto."]
    if r.get("recientes_pct") is not None:
        L.append(f"{r['recientes_pct']} % de las fuentes son de los últimos 10 años.")
    L.append(f"{plural(r.get('con_doi', 0), 'referencia', 'referencias')} con DOI.")
    doi = r.get("doi") or {}
    if doi:
        cont: dict[str, int] = {}
        for e in doi.values():
            cont[e["estado"]] = cont.get(e["estado"], 0) + 1
        L.append("Verificación de DOI en Crossref: " +
                 ", ".join(f"{v} {ESTADO_DOI.get(k, k.replace('_', ' '))}" for k, v in cont.items()) + ".")
    return L


# ---------------------------------------------------------------- Markdown
def a_markdown(res: Resultado) -> str:
    v = vista(res)
    _, etiqueta, explicacion = v["veredicto"]
    L = ["# Informe de revisión metodológica", "", f"## {v['titulo']}", "",
         f"- **Documento:** {v['archivo']}", f"- **Fecha:** {v['fecha']}"]
    if v["asignatura"]:
        L.append(f"- **Asignatura:** {v['asignatura']}")
    L += [f"- **Tipo de revisión:** {v['tipo']}", ""]
    L += [f"> ⚠️ {a}" for a in res.avisos] + ([""] if res.avisos else [])
    ap, g = v["ap"], v["g"]
    L += ["## 1. Resumen", "", f"**Valoración general: {etiqueta}.** {explicacion}", "",
          f"- Apartados de la rúbrica: ✅ {ap['Cumple']} cumplen · 🟡 {ap['Parcial']} parciales · ❌ {ap['No cumple']} no cumplen "
          f"(de {v['total_ap']}).",
          f"- Observaciones: {g['Crítico']} de prioridad alta · {g['Importante']} de prioridad media · {g['Menor']} de prioridad baja.",
          "", (("**Comentario del revisor:** " + res.resumen) if res.usado_ia else res.resumen) or "—", "",
          "## 2. Lo que está bien", ""]
    L += [f"- ✔️ {f}" for f in res.fortalezas] or ["- No se identificaron fortalezas destacables en esta revisión."]
    L += ["", "## 3. Cumplimiento por apartado de la rúbrica", "",
          "| Apartado | Palabras | Rango | Estado | Observación |", "|---|---|---|---|---|"]
    for c in res.cumplimiento:
        L.append(f"| {c.apartado} | {_palabras(c)} | {_rango(c)} | {ICONO.get(c.estado, '')} {c.estado} | {c.observacion} |")
    L += ["", "## 4. Lo que debe corregir", ""]
    if not v["hallazgos"]:
        L.append("No se encontraron observaciones.")
    n = 0
    for grav, (prio, expl) in PRIORIDAD.items():
        grupo = [h for h in v["hallazgos"] if h.gravedad == grav]
        if not grupo:
            continue
        L += [f"### {prio} · {grav} ({len(grupo)})", f"*{expl}*", ""]
        for h in grupo:
            n += 1
            L.append(f"**{n}. {h.apartado}** — {h.problema}  ")
            L.append(f"<sub>{ORIGEN.get(h.origen, '')}</sub>")
            L += [f"- **{etq}:** {val}" for etq, val in _detalles(h)]
            if h.casos:
                L.append("- **Casos:**")
                L += [f"  - {c}" for c in h.casos]
            L.append("")
    if res.descartadas:
        L += [f"*{_nota_descartadas(res)}*", ""] + [f"- {x}" for x in res.descartadas] + [""]
    L += ["## 5. Coherencia metodológica", "",
          "Cadena: título → problema → pregunta → objetivos → variables → indicadores → instrumentos.", ""]
    if res.coherencia:
        L += ["| Eslabón | Estado | Comentario |", "|---|---|---|"]
        L += [f"| {c.get('eslabon', '')} | {ICONO_COH.get(c.get('estado', ''), '')} {c.get('estado', '')} | "
              f"{c.get('comentario', '')} |" for c in res.coherencia]
    else:
        L.append("No evaluada: requiere la revisión profunda con IA.")
    L += ["", "## 6. Referencias", ""] + [f"- {x}" for x in _resumen_referencias(res.referencias)]
    L += ["", "## 7. Plan de acción", ""]
    L += [f"{i}. [ ] {t}" for i, t in enumerate(res.tareas, 1)] or ["—"]
    L += ["", "## 8. Preguntas para el estudiante", ""]
    L += [f"- {p}" for p in res.preguntas] or ["—"]
    c = _crono(res)
    L += ["", "## 9. Cronograma", ""] + [c["cabecera"]] + [f"> ⚠️ {a}" for a in c["avisos"]]
    if c["aciertos"]:
        L += [""] + [f"- ✔️ {a}" for a in c["aciertos"]]
    for n, h in enumerate(c["hallazgos"], 1):
        L += ["", f"**C{n}. [{h.gravedad} · {h.tipo} · {h.base}]** {h.problema}  "]
        L += [f"- **{etq}:** {val}" for etq, val in _detalles_crono(h)]
        L += [f"  - {x}" for x in h.casos]
    if c["descartadas"]:
        L += ["", f"*{c['nota_descartadas']}*"] + [f"- {x}" for x in c["descartadas"]]
    L += ["", "---", f"*{NOTA_FINAL}*"]
    return "\n".join(L)


# ---------------------------------------------------------------- cronograma (sección aparte)
def _crono(res: Resultado) -> dict:
    """Texto común de la sección «Cronograma». No afecta la valoración del documento."""
    c = res.cronograma or {}
    estado = c.get("estado", "no_adjunto")
    hs = sorted(c.get("hallazgos", []), key=lambda h: Resultado.ORDEN.get(h.gravedad, 3))
    if estado == "no_adjunto":
        cab = "No se adjuntó cronograma; no se evaluó."
    elif estado == "no_interpretable":
        cab = "No pude interpretar el formato del cronograma; no se hizo ninguna afirmación sobre él."
    else:
        fuente = (f"archivo «{c.get('archivo')}»" if c.get("origen") == "xlsx" else f"tabla del documento «{c.get('archivo')}»")
        imp = sum(1 for h in hs if h.gravedad == "Importante")
        men = sum(1 for h in hs if h.gravedad == "Menor")
        cab = (f"Fuente: {fuente}; {plural(c.get('actividades', 0), 'actividad', 'actividades')} en "
               f"{plural(c.get('fases', 0), 'fase', 'fases')}. " +
               (f"Observaciones del cronograma: {plural(imp, 'importante')}, {plural(men, 'menor', 'menores')}. "
                if hs else "No se encontraron problemas en el cronograma. ") +
               "Esta sección se reporta aparte y no cambia la valoración del documento.")
    avisos = [a for a in c.get("avisos", []) if not (estado == "no_interpretable" and a.startswith("No pude interpretar"))]
    desc = c.get("descartadas", [])
    nota = (f"{plural(len(desc), 'observación de la IA se descartó', 'observaciones de la IA se descartaron')} al "
            "comprobarlas contra el cronograma y el documento:") if desc else ""
    return {"cabecera": cab, "avisos": avisos, "aciertos": c.get("aciertos", []), "hallazgos": hs,
            "descartadas": desc, "nota_descartadas": nota}


def _detalles_crono(h: Hallazgo) -> list[tuple[str, str]]:
    filas = [("Evidencia", h.evidencia), ("Recomendación", h.correccion)]
    if h.notas:
        filas.append(("Control del revisor", " ".join(h.notas)))
    return [(k, v) for k, v in filas if v]


# -------------------------------------------------------------------- HTML
CSS = """
:root{--azul:#17324d;--texto:#1d2b38;--suave:#5b6b7b;--borde:#d9e1e8;--fondo:#f4f7fa;
--verde:#1e7d52;--verde-f:#e6f4ec;--ambar:#a86400;--ambar-f:#fff3dc;--rojo:#b3261e;--rojo-f:#fdeceb;--gris-f:#eef2f6}
*{box-sizing:border-box}body{margin:0;background:var(--fondo);color:var(--texto);
font-family:system-ui,-apple-system,"Segoe UI",sans-serif;line-height:1.5}
.doc{max-width:960px;margin:0 auto;padding:1.5rem 1rem 2rem}
.portada{background:var(--azul);color:#fff;border-radius:14px;padding:1.4rem 1.6rem;margin-bottom:1.2rem}
.portada small{letter-spacing:.08em;text-transform:uppercase;color:#a9bfd4;font-weight:600}
.portada h1{margin:.3rem 0 .9rem;font-size:1.55rem;line-height:1.25}
.meta{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:.4rem 1.2rem;font-size:.9rem}
.meta div{min-width:0;overflow-wrap:anywhere}.meta b{display:block;color:#a9bfd4;font-weight:600;font-size:.75rem;text-transform:uppercase;letter-spacing:.05em}
section{background:#fff;border:1px solid var(--borde);border-radius:14px;padding:1.2rem 1.4rem;margin-bottom:1.1rem}
h2{font-size:1.15rem;margin:0 0 .8rem;color:var(--azul)}h3{font-size:1rem;margin:1.1rem 0 .2rem}
.veredicto{border-radius:12px;padding:.9rem 1.1rem;margin-bottom:1rem;border-left:6px solid}
.veredicto b{font-size:1.1rem;display:block}
.v-rojo{background:var(--rojo-f);border-color:var(--rojo)}.v-ambar{background:var(--ambar-f);border-color:var(--ambar)}
.v-verde{background:var(--verde-f);border-color:var(--verde)}
.cifras{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:.6rem;margin-bottom:1rem}
.cifra{border:1px solid var(--borde);border-radius:10px;padding:.6rem .8rem}
.cifra span{display:block;font-size:1.6rem;font-weight:700;line-height:1.1}.cifra small{color:var(--suave)}
.c-verde span{color:var(--verde)}.c-ambar span{color:var(--ambar)}.c-rojo span{color:var(--rojo)}.c-gris span{color:var(--suave)}
ul.bien{list-style:none;padding:0;margin:0}ul.bien li{padding:.45rem .7rem .45rem 2rem;position:relative;
background:var(--verde-f);border-radius:8px;margin-bottom:.4rem}
ul.bien li::before{content:"✔";position:absolute;left:.7rem;color:var(--verde);font-weight:700}
table{border-collapse:collapse;width:100%;font-size:.92rem}th,td{text-align:left;vertical-align:top;
padding:.5rem .6rem;border-bottom:1px solid var(--borde);overflow-wrap:anywhere}th{background:var(--gris-f);font-size:.82rem;
text-transform:uppercase;letter-spacing:.03em;color:var(--suave)}
.est{display:inline-block;padding:.12rem .55rem;border-radius:99px;font-size:.8rem;font-weight:600;white-space:nowrap}
.e-Cumple,.e-Coherente{background:var(--verde-f);color:var(--verde)}.e-Parcial{background:var(--ambar-f);color:var(--ambar)}
.e-No-cumple,.e-Se-rompe{background:var(--rojo-f);color:var(--rojo)}
.prio{margin:1.2rem 0 .5rem;padding-bottom:.3rem;border-bottom:2px solid var(--borde)}
.prio small{display:block;color:var(--suave);font-weight:400}
.h{border:1px solid var(--borde);border-left:5px solid;border-radius:10px;padding:.8rem 1rem;margin:.6rem 0;break-inside:avoid}
.h-Crítico{border-left-color:var(--rojo)}.h-Importante{border-left-color:var(--ambar)}.h-Menor{border-left-color:#8a99a8}
.h .cab{display:flex;gap:.5rem;align-items:center;flex-wrap:wrap;margin-bottom:.3rem}
.chip{background:var(--gris-f);border-radius:6px;padding:.1rem .5rem;font-size:.8rem;font-weight:600}
.origen{color:var(--suave);font-size:.78rem;margin-left:auto}
.h p.problema{margin:.1rem 0 .5rem;font-weight:600}
.h dl{display:grid;grid-template-columns:140px 1fr;gap:.25rem .8rem;margin:0;font-size:.92rem}
.h dt{color:var(--suave);font-weight:600}.h dd{margin:0}.h dd.corr{color:var(--verde);font-weight:500}
.h ul{margin:.2rem 0 0;padding-left:1.1rem}.h dt.nover{color:var(--ambar)}.h dd.ctrl{color:var(--suave);font-size:.88rem}
details.desc{margin-top:1rem;color:var(--suave);font-size:.9rem}details.desc summary{cursor:pointer}
ol.plan{padding-left:0;list-style:none;counter-reset:p;margin:0}ol.plan li{counter-increment:p;padding:.5rem .6rem .5rem 3.2rem;
position:relative;border-bottom:1px solid var(--borde)}ol.plan li::before{content:"☐ " counter(p) ".";position:absolute;left:.6rem;
font-weight:700;color:var(--azul)}
.aviso{background:var(--ambar-f);border-radius:10px;padding:.7rem 1rem;margin-bottom:1rem}
.nota{color:var(--suave);font-size:.85rem;text-align:center;margin-top:1rem}
@media (max-width:640px){.portada h1{font-size:1.25rem}.h dl{grid-template-columns:1fr}.h dt{margin-top:.3rem}
table,tbody,tr,td{display:block;width:100%}tr.enc{display:none}tr{border:1px solid var(--borde);border-radius:8px;
margin:.6rem 0;overflow:hidden}td{border-bottom:1px solid var(--gris-f)}
td::before{content:attr(data-label);display:block;font-weight:600;font-size:.75rem;color:var(--suave)}}
@media print{body{background:#fff}section,.portada{break-inside:avoid-page}.portada{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""


def _estado_html(estado: str) -> str:
    return f"<span class='est e-{html.escape(estado.replace(' ', '-'))}'>{html.escape(estado)}</span>"


def a_html(res: Resultado) -> str:
    e = html.escape
    v = vista(res)
    color, etiqueta, explicacion = v["veredicto"]
    ap, g = v["ap"], v["g"]

    def tabla(cols, filas):
        cab = "<tr class='enc'>" + "".join(f"<th>{c}</th>" for c in cols) + "</tr>"
        cuerpo = "".join("<tr>" + "".join(f"<td data-label='{c}'>{x}</td>" for c, x in zip(cols, f)) + "</tr>" for f in filas)
        return f"<table>{cab}{cuerpo}</table>"

    o = [f"<!doctype html><html lang='es'><meta charset='utf-8'>"
         f"<meta name='viewport' content='width=device-width,initial-scale=1'><title>Informe de revisión</title>"
         f"<style>{CSS}</style><body><div class='doc'>",
         "<div class='portada'><small>Informe de revisión metodológica</small>",
         f"<h1>{e(v['titulo'])}</h1><div class='meta'>",
         f"<div><b>Documento</b>{e(v['archivo'])}</div><div><b>Fecha</b>{v['fecha']}</div>"]
    if v["asignatura"]:
        o.append(f"<div><b>Asignatura</b>{e(v['asignatura'])}</div>")
    o.append(f"<div><b>Tipo de revisión</b>{e(v['tipo'])}</div></div></div>")
    o += [f"<div class='aviso'>⚠️ {e(a)}</div>" for a in res.avisos]

    # 1. Resumen
    o += ["<section><h2>1. Resumen</h2>",
          f"<div class='veredicto v-{color}'><b>{etiqueta}</b>{explicacion}</div><div class='cifras'>",
          f"<div class='cifra c-verde'><span>{ap['Cumple']}</span><small>{"apartado cumple" if ap['Cumple'] == 1 else "apartados cumplen"}</small></div>",
          f"<div class='cifra c-ambar'><span>{ap['Parcial']}</span><small>{"apartado parcial" if ap['Parcial'] == 1 else "apartados parciales"}</small></div>",
          f"<div class='cifra c-rojo'><span>{ap['No cumple']}</span><small>{"apartado no cumple" if ap['No cumple'] == 1 else "apartados no cumplen"}</small></div>",
          f"<div class='cifra c-rojo'><span>{g['Crítico']}</span><small>prioridad alta</small></div>",
          f"<div class='cifra c-ambar'><span>{g['Importante']}</span><small>prioridad media</small></div>",
          f"<div class='cifra c-gris'><span>{g['Menor']}</span><small>prioridad baja</small></div></div>",
          f"<p>{'<b>Comentario del revisor:</b> ' if res.usado_ia else ''}{e(res.resumen or '—')}</p></section>"]

    # 2. Lo que está bien
    o.append("<section><h2>2. Lo que está bien</h2>")
    o.append("<ul class='bien'>" + "".join(f"<li>{e(f)}</li>" for f in res.fortalezas) + "</ul>" if res.fortalezas
             else "<p>No se identificaron fortalezas destacables en esta revisión.</p>")
    o.append("</section>")

    # 3. Cumplimiento
    o.append("<section><h2>3. Cumplimiento por apartado de la rúbrica</h2>")
    o.append(tabla(("Apartado", "Palabras", "Rango", "Estado", "Observación"),
                   [(e(c.apartado), e(_palabras(c)), _rango(c), _estado_html(c.estado), e(c.observacion))
                    for c in res.cumplimiento]))
    o.append("</section>")

    # 4. Lo que debe corregir
    o.append("<section><h2>4. Lo que debe corregir</h2>")
    if not v["hallazgos"]:
        o.append("<p>No se encontraron observaciones.</p>")
    n = 0
    for grav, (prio, expl) in PRIORIDAD.items():
        grupo = [h for h in v["hallazgos"] if h.gravedad == grav]
        if not grupo:
            continue
        o.append(f"<h3 class='prio'>{prio} · {grav} ({len(grupo)})<small>{expl}</small></h3>")
        for h in grupo:
            n += 1
            filas = "".join(f"<dt{' class=nover' if 'no localizada' in etq else ''}>{etq}</dt>"
                            f"<dd{' class=corr' if etq == 'Cómo corregirlo' else ' class=ctrl' if etq == 'Control del revisor' else ''}>{e(val)}</dd>"
                            for etq, val in _detalles(h))
            if h.casos:
                filas += "<dt>Casos</dt><dd><ul>" + "".join(f"<li>{e(c)}</li>" for c in h.casos) + "</ul></dd>"
            o.append(f"<div class='h h-{h.gravedad}'><div class='cab'><b>{n}.</b><span class='chip'>{e(h.apartado)}</span>"
                     f"<span class='origen'>{ORIGEN.get(h.origen, '')}</span></div>"
                     f"<p class='problema'>{e(h.problema)}</p><dl>{filas}</dl></div>")

    # 5. Coherencia
    if res.descartadas:
        o.append(f"<details class='desc'><summary>{e(_nota_descartadas(res))}</summary><ul>" +
                 "".join(f"<li>{e(x)}</li>" for x in res.descartadas) + "</ul></details>")
    o.append("</section>")
    o.append("<section><h2>5. Coherencia metodológica</h2><p style='color:var(--suave);margin-top:0'>Cadena: título → "
             "problema → pregunta → objetivos → variables → indicadores → instrumentos.</p>")
    if res.coherencia:
        o.append(tabla(("Eslabón", "Estado", "Comentario"),
                       [(e(c.get("eslabon", "")), _estado_html(c.get("estado", "")), e(c.get("comentario", "")))
                        for c in res.coherencia]))
    else:
        o.append("<p>No evaluada: requiere la revisión profunda con IA.</p>")
    o.append("</section>")

    # 6. Referencias
    refs = _resumen_referencias(res.referencias)
    if refs:
        o.append("<section><h2>6. Referencias</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in refs) + "</ul></section>")

    # 7. Plan y 8. Preguntas
    o.append("<section><h2>7. Plan de acción</h2>")
    o.append("<ol class='plan'>" + "".join(f"<li>{e(t)}</li>" for t in res.tareas) + "</ol>" if res.tareas else "<p>—</p>")
    o.append("</section>")
    if res.preguntas:
        o.append("<section><h2>8. Preguntas para el estudiante</h2><ul>" +
                 "".join(f"<li>{e(p)}</li>" for p in res.preguntas) + "</ul></section>")
    c = _crono(res)
    o.append(f"<section><h2>9. Cronograma</h2><p>{e(c['cabecera'])}</p>")
    o += [f"<div class='aviso'>⚠️ {e(a)}</div>" for a in c["avisos"]]
    if c["aciertos"]:
        o.append("<ul class='bien'>" + "".join(f"<li>{e(a)}</li>" for a in c["aciertos"]) + "</ul>")
    for n, h in enumerate(c["hallazgos"], 1):
        filas = "".join(f"<dt>{etq}</dt><dd{' class=corr' if etq == 'Recomendación' else ' class=ctrl' if etq == 'Control del revisor' else ''}>{e(val)}</dd>"
                        for etq, val in _detalles_crono(h))
        if h.casos:
            filas += "<dt>Casos</dt><dd><ul>" + "".join(f"<li>{e(x)}</li>" for x in h.casos) + "</ul></dd>"
        o.append(f"<div class='h h-{h.gravedad}'><div class='cab'><b>C{n}.</b><span class='chip'>{e(h.tipo)}</span>"
                 f"<span class='chip'>{e(h.gravedad)}</span><span class='origen'>{e(h.base)}</span></div>"
                 f"<p class='problema'>{e(h.problema)}</p><dl>{filas}</dl></div>")
    if c["descartadas"]:
        o.append(f"<details class='desc'><summary>{e(c['nota_descartadas'])}</summary><ul>" +
                 "".join(f"<li>{e(x)}</li>" for x in c["descartadas"]) + "</ul></details>")
    o.append("</section>")
    o.append(f"<p class='nota'>{NOTA_FINAL}</p></div></body></html>")
    return "\n".join(o)


# -------------------------------------------------------------------- Word
AZUL, VERDE, AMBAR, ROJO, GRIS = "17324D", "1E7D52", "A86400", "B3261E", "5B6B7B"
FONDO = {"Cumple": "E6F4EC", "Coherente": "E6F4EC", "Parcial": "FFF3DC", "No cumple": "FDECEB", "Se rompe": "FDECEB"}
COLOR_GRAV = {"Crítico": ROJO, "Importante": AMBAR, "Menor": GRIS}


def _sombrear(celda, color: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), color)
    celda._tc.get_or_add_tcPr().append(shd)


def _texto(parrafo, texto: str, negrita=False, color: str | None = None, tam: float | None = None, cursiva=False):
    from docx.shared import Pt, RGBColor
    r = parrafo.add_run(texto)
    r.bold, r.italic = negrita, cursiva
    if color:
        r.font.color.rgb = RGBColor.from_string(color)
    if tam:
        r.font.size = Pt(tam)
    return r


def a_docx(res: Resultado, ruta: str) -> None:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt, RGBColor

    v = vista(res)
    color, etiqueta, explicacion = v["veredicto"]
    ap, g = v["ap"], v["g"]
    w = Document()
    for s in w.sections:
        s.left_margin = s.right_margin = Cm(2.2)
        s.top_margin = s.bottom_margin = Cm(2)
    w.styles["Normal"].font.name = "Calibri"
    w.styles["Normal"].font.size = Pt(10.5)
    for nivel in (1, 2):
        st = w.styles[f"Heading {nivel}"]
        st.font.color.rgb = RGBColor.from_string(AZUL)
        st.font.name = "Calibri"

    def titulo(texto, nivel=1):
        return w.add_heading(texto, nivel)

    def tabla(cabecera, filas, anchos=None, estado_col=None):
        t = w.add_table(rows=1, cols=len(cabecera))
        t.style = "Table Grid"
        for i, x in enumerate(cabecera):
            c = t.rows[0].cells[i]
            c.text = ""
            _texto(c.paragraphs[0], x, negrita=True, color="FFFFFF", tam=9.5)
            _sombrear(c, AZUL)
        for fila in filas:
            celdas = t.add_row().cells
            for i, x in enumerate(fila):
                celdas[i].text = ""
                _texto(celdas[i].paragraphs[0], str(x), tam=9.5, negrita=(i == estado_col))
                if i == estado_col and x in FONDO:
                    _sombrear(celdas[i], FONDO[x])
        if anchos:
            for fila in t.rows:
                for i, a in enumerate(anchos):
                    fila.cells[i].width = Cm(a)
        return t

    # Portada
    p = w.add_paragraph()
    _texto(p, "INFORME DE REVISIÓN METODOLÓGICA", negrita=True, color=GRIS, tam=10)
    p = w.add_paragraph()
    _texto(p, v["titulo"], negrita=True, color=AZUL, tam=18)
    meta = [("Documento", v["archivo"]), ("Fecha", v["fecha"])]
    if v["asignatura"]:
        meta.append(("Asignatura", v["asignatura"]))
    meta.append(("Tipo de revisión", v["tipo"]))
    t = w.add_table(rows=0, cols=2)
    for k, val in meta:
        c = t.add_row().cells
        _texto(c[0].paragraphs[0], k, negrita=True, color=GRIS, tam=9.5)
        _texto(c[1].paragraphs[0], val, tam=9.5)
        c[0].width, c[1].width = Cm(4), Cm(12.5)
    for a in res.avisos:
        p = w.add_paragraph()
        _texto(p, "Aviso: ", negrita=True, color=AMBAR)
        _texto(p, a)

    # 1. Resumen
    titulo("1. Resumen")
    t = w.add_table(rows=1, cols=1)
    c = t.rows[0].cells[0]
    _sombrear(c, {"rojo": "FDECEB", "ambar": "FFF3DC", "verde": "E6F4EC"}[color])
    _texto(c.paragraphs[0], f"Valoración general: {etiqueta}", negrita=True, tam=12,
           color={"rojo": ROJO, "ambar": AMBAR, "verde": VERDE}[color])
    _texto(c.add_paragraph(), explicacion)
    w.add_paragraph()
    t = w.add_table(rows=2, cols=6)
    t.style = "Table Grid"
    cifras = [(ap["Cumple"], "apartado cumple" if ap["Cumple"] == 1 else "apartados cumplen", VERDE),
              (ap["Parcial"], "apartado parcial" if ap["Parcial"] == 1 else "apartados parciales", AMBAR),
              (ap["No cumple"], "apartado no cumple" if ap["No cumple"] == 1 else "apartados no cumplen", ROJO), (g["Crítico"], "prioridad alta", ROJO),
              (g["Importante"], "prioridad media", AMBAR), (g["Menor"], "prioridad baja", GRIS)]
    for i, (num, txt, col) in enumerate(cifras):
        a, b = t.rows[0].cells[i], t.rows[1].cells[i]
        a.paragraphs[0].alignment = b.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _texto(a.paragraphs[0], str(num), negrita=True, color=col, tam=18)
        _texto(b.paragraphs[0], txt, color=GRIS, tam=8.5)
    p = w.add_paragraph()
    if res.usado_ia:
        _texto(p, "Comentario del revisor: ", negrita=True)
    _texto(p, res.resumen or "—")

    # 2. Lo que está bien
    titulo("2. Lo que está bien")
    if res.fortalezas:
        for f in res.fortalezas:
            p = w.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6)
            p.paragraph_format.first_line_indent = Cm(-0.6)
            p.paragraph_format.space_after = Pt(3)
            _texto(p, "✔  ", negrita=True, color=VERDE)
            _texto(p, f)
    else:
        w.add_paragraph("No se identificaron fortalezas destacables en esta revisión.")

    # 3. Cumplimiento
    titulo("3. Cumplimiento por apartado de la rúbrica")
    tabla(("Apartado", "Palabras", "Rango", "Estado", "Observación"),
          [(c.apartado, _palabras(c), _rango(c), c.estado, c.observacion) for c in res.cumplimiento],
          anchos=(3.6, 2.4, 1.8, 2.0, 6.8), estado_col=3)

    # 4. Lo que debe corregir
    titulo("4. Lo que debe corregir")
    if not v["hallazgos"]:
        w.add_paragraph("No se encontraron observaciones.")
    n = 0
    for grav, (prio, expl) in PRIORIDAD.items():
        grupo = [h for h in v["hallazgos"] if h.gravedad == grav]
        if not grupo:
            continue
        h2 = titulo(f"{prio} · {grav} ({len(grupo)})", 2)
        for r in h2.runs:
            r.font.color.rgb = RGBColor.from_string(COLOR_GRAV[grav])
        p = w.add_paragraph()
        _texto(p, expl, cursiva=True, color=GRIS)
        for h in grupo:
            n += 1
            p = w.add_paragraph()
            p.paragraph_format.space_before = Pt(8)
            p.paragraph_format.keep_with_next = True
            _texto(p, f"{n}. ", negrita=True, color=COLOR_GRAV[grav])
            _texto(p, f"[{h.apartado}] ", negrita=True, color=AZUL)
            _texto(p, h.problema, negrita=True)
            _texto(p, f"   {ORIGEN.get(h.origen, '')}", color=GRIS, tam=8.5)
            detalles = _detalles(h) + ([("Casos", "\n".join(f"• {c}" for c in h.casos))] if h.casos else [])
            if detalles:
                t = w.add_table(rows=0, cols=2)
                t.style = "Table Grid"
                for etq, val in detalles:
                    c = t.add_row().cells
                    _sombrear(c[0], "EEF2F6")
                    _texto(c[0].paragraphs[0], etq, negrita=True, color=AMBAR if "no localizada" in etq else GRIS, tam=9)
                    _texto(c[1].paragraphs[0], val, tam=9.5, color=VERDE if etq == "Cómo corregirlo" else None)
                    c[0].width, c[1].width = Cm(3.4), Cm(13.2)

    if res.descartadas:
        p = w.add_paragraph()
        p.paragraph_format.space_before = Pt(8)
        _texto(p, _nota_descartadas(res), cursiva=True, color=GRIS, tam=9)
        for x in res.descartadas:
            _texto(w.add_paragraph(style="List Bullet"), x, color=GRIS, tam=9)

    # 5. Coherencia
    titulo("5. Coherencia metodológica")
    p = w.add_paragraph()
    _texto(p, "Cadena: título → problema → pregunta → objetivos → variables → indicadores → instrumentos.",
           cursiva=True, color=GRIS)
    if res.coherencia:
        tabla(("Eslabón", "Estado", "Comentario"),
              [(c.get("eslabon", ""), c.get("estado", ""), c.get("comentario", "")) for c in res.coherencia],
              anchos=(4.2, 2.2, 10.2), estado_col=1)
    else:
        w.add_paragraph("No evaluada: requiere la revisión profunda con IA.")

    # 6. Referencias
    refs = _resumen_referencias(res.referencias)
    if refs:
        titulo("6. Referencias")
        for x in refs:
            w.add_paragraph(x, style="List Bullet")

    # 7. Plan y 8. Preguntas
    titulo("7. Plan de acción")
    for i, tarea in enumerate(res.tareas, 1):
        p = w.add_paragraph()
        _texto(p, f"☐  {i}. ", negrita=True, color=AZUL)
        _texto(p, tarea)
    if not res.tareas:
        w.add_paragraph("—")
    if res.preguntas:
        titulo("8. Preguntas para el estudiante")
        for q in res.preguntas:
            w.add_paragraph(q, style="List Bullet")
    c = _crono(res)
    titulo("9. Cronograma")
    w.add_paragraph(c["cabecera"])
    for a in c["avisos"]:
        p = w.add_paragraph()
        _texto(p, "Aviso: ", negrita=True, color=AMBAR)
        _texto(p, a)
    for a in c["aciertos"]:
        p = w.add_paragraph()
        _texto(p, "✔  ", negrita=True, color=VERDE)
        _texto(p, a)
    for n, h in enumerate(c["hallazgos"], 1):
        p = w.add_paragraph()
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.keep_with_next = True
        _texto(p, f"C{n}. ", negrita=True, color=COLOR_GRAV.get(h.gravedad, GRIS))
        _texto(p, f"[{h.gravedad} · {h.tipo} · {h.base}] ", negrita=True, color=AZUL)
        _texto(p, h.problema, negrita=True)
        detalles = _detalles_crono(h) + ([("Casos", "\n".join(f"• {x}" for x in h.casos))] if h.casos else [])
        t = w.add_table(rows=0, cols=2)
        t.style = "Table Grid"
        for etq, val in detalles:
            fila = t.add_row().cells
            _sombrear(fila[0], "EEF2F6")
            _texto(fila[0].paragraphs[0], etq, negrita=True, color=GRIS, tam=9)
            _texto(fila[1].paragraphs[0], val, tam=9.5, color=VERDE if etq == "Recomendación" else None)
            fila[0].width, fila[1].width = Cm(3.4), Cm(13.2)
    if c["descartadas"]:
        p = w.add_paragraph()
        p.paragraph_format.space_before = Pt(8)
        _texto(p, c["nota_descartadas"], cursiva=True, color=GRIS, tam=9)
        for x in c["descartadas"]:
            _texto(w.add_paragraph(style="List Bullet"), x, color=GRIS, tam=9)
    p = w.add_paragraph()
    p.paragraph_format.space_before = Pt(14)
    _texto(p, NOTA_FINAL, cursiva=True, color=GRIS, tam=9)
    w.save(ruta)
