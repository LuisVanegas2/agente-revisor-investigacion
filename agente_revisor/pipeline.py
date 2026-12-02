"""Une todas las fases: extractor → reglas → referencias → (IA) → resultado."""
from __future__ import annotations

import copy
import threading

from . import extractor, ia, referencias, reglas
from .config import cargar_rubrica
from .modelos import Resultado, agrupar_hallazgos, plural, resumen_gravedad


def revisar(ruta: str, usar_ia: bool = True, verificar_doi: bool = True, api_key: str | None = None,
            modelo: str | None = None, transporte=None, rubrica: dict | None = None,
            abrir_doi=None, proveedor: str | None = None, auditoria: bool | None = None,
            cronograma: str | None = None, llamar_cronograma=None) -> Resultado:
    """Revisa el documento. `cronograma` (opcional) es la ruta de un .xlsx; si no se da, se busca una tabla de
    cronograma dentro del documento. El cronograma se reporta aparte y no cambia el estado general."""
    rubrica = rubrica or cargar_rubrica()
    doc = extractor.cargar(ruta, rubrica)
    cumpl, hall = reglas.revisar(doc, rubrica)
    hall_ref, info_ref = referencias.analizar(doc, rubrica, verificar_doi=verificar_doi, abrir=abrir_doi)
    res = Resultado(documento=doc, cumplimiento=cumpl, hallazgos=agrupar_hallazgos(hall + hall_ref),
                    referencias=info_ref)
    res.avisos.extend(doc.avisos)
    if info_ref.get("aviso_doi"):
        res.avisos.append(info_ref["aviso_doi"])
    _estado_referencias(res)

    palabras = sum(s.palabras + s.palabras_tablas for s in doc.secciones)
    if palabras < 80:
        res.avisos.append(f"El documento casi no tiene texto legible ({palabras} palabras). Si es un PDF escaneado, "
                          "usa el .docx original o un PDF con texto seleccionable.")
        usar_ia = False
    # El cronograma se revisa aparte; su revisión con IA arranca en paralelo con la del documento (sobre una
    # copia) para no esperar una llamada más. Solo se usa si el documento lo revisó el mismo motor.
    from . import cronograma as crono
    crono_res = crono.revisar_cronograma(doc, cronograma)
    paralelo = None
    if usar_ia:
        refs = [r.texto for r in referencias.parsear_referencias(doc)]
        previsto = proveedor
        if previsto is None and transporte is None:
            from .proveedores import candidatos, cargar_config
            lista = candidatos(cargar_config())
            previsto = lista[0] if lista else None
        if crono_res["estado"] == "revisado" and (previsto or llamar_cronograma):
            paralelo = _en_paralelo(crono.revisar_con_ia, copy.deepcopy(crono_res), doc, refs,
                                    previsto or "simulado", llamar_cronograma, previsto or "simulado")
        try:
            salida = ia.revisar_con_ia(doc, res, rubrica, refs, api_key=api_key, modelo=modelo, transporte=transporte,
                                     proveedor=proveedor)
            ia.integrar(res, salida, doc, refs)
            if auditoria is None:
                from .proveedores import cargar_config
                auditoria = transporte is None and bool(cargar_config().get("auditoria", True))
            if auditoria:
                ia.auditar(res, doc, refs, res.motor or proveedor)
        except ia.ErrorAPI as e:
            ia.log.warning("Revisión con IA no disponible: %s", e)
            res.avisos.append("No se pudo completar la revisión con IA. Se muestran solo las revisiones automáticas.")
    res.fortalezas = res.fortalezas + _fortalezas_automaticas(res)  # primero las del análisis metodológico
    if res.usado_ia:
        res.coherencia = _coherencia(res)
    _resumen_y_plan(res)  # siempre desde el resultado final (después de la segunda revisión)

    # Cronograma (opcional): aparte; no toca hallazgos, resumen ni estado del documento.
    res.cronograma = crono_res
    motor = res.motor or proveedor  # el mismo motor que respondió para el documento
    if crono_res["estado"] == "revisado" and res.usado_ia and (motor or llamar_cronograma):
        if paralelo and paralelo["motor"] == (motor or "simulado"):
            paralelo["hilo"].join()
            if "error" in paralelo:
                raise paralelo["error"]
            res.cronograma = paralelo["copia"]
        else:  # el documento lo revisó otro motor: se repite con ese motor, como antes
            refs = [r.texto for r in referencias.parsear_referencias(doc)]
            crono.revisar_con_ia(res.cronograma, doc, refs, motor or "simulado", llamar=llamar_cronograma)
    # Si la revisión del documento falló, la del cronograma en paralelo se descarta (trabaja sobre una copia).
    return res


def _en_paralelo(funcion, copia: dict, doc, refs: list[str], proveedor: str, llamar, motor: str) -> dict:
    """Ejecuta la revisión del cronograma con IA en un hilo, sobre `copia`, y guarda cualquier error para
    relanzarlo después (así un fallo inesperado no se pierde en el hilo)."""
    estado = {"copia": copia, "motor": motor}

    def correr():
        try:
            funcion(copia, doc, refs, proveedor, llamar=llamar)
        except BaseException as e:  # noqa: BLE001
            estado["error"] = e

    estado["hilo"] = threading.Thread(target=correr, daemon=True)
    estado["hilo"].start()
    return estado


def _coherencia(res: Resultado) -> list[dict]:
    """El estado de cada eslabón sale de los hallazgos comprobados: Crítico → Se rompe; Importante → Parcial;
    solo Menores o ninguno → Coherente. Así no depende del texto del modelo ni cambia entre corridas."""
    from .modelos import ESLABONES, recortar
    filas = []
    for e in ESLABONES:
        hs = [h for h in res.hallazgos if h.eslabon == e]
        graves = [h for h in hs if h.gravedad in ("Crítico", "Importante")]
        menores = [h for h in hs if h.gravedad == "Menor"]
        if any(h.gravedad == "Crítico" for h in hs):
            estado = "Se rompe"
        elif graves:
            estado = "Parcial"
        else:
            estado = "Coherente"
        if graves:
            comentario = " ".join(f"{_primera_frase(h.problema)}" for h in graves)
            if menores:
                comentario += f" Además, {plural(len(menores), 'observación menor', 'observaciones menores')}."
        elif menores:
            comentario = "Se sostiene. Observación menor: " + " ".join(_primera_frase(h.problema) for h in menores)
        else:
            comentario = "Se sostiene; no hay observaciones sobre este eslabón."
        filas.append({"eslabon": e, "estado": estado, "comentario": comentario})
    return filas


def _primera_frase(texto: str) -> str:
    """Primera oración completa (sin «…»)."""
    import re as _re
    m = _re.match(r"(.+?[.!?])(\s|$)", (texto or "").strip())
    return (m.group(1) if m else (texto or "").strip().rstrip(".") + ".")


def _resumen_y_plan(res: Resultado) -> None:
    """El resumen y el plan de acción salen de los hallazgos que sobrevivieron a todos los controles."""
    from .modelos import recortar
    ap = {e: sum(1 for c in res.cumplimiento if c.estado == e) for e in ("Cumple", "Parcial", "No cumple")}
    hs = res.hallazgos_ordenados()
    n = {g: sum(1 for h in hs if h.gravedad == g) for g in ("Crítico", "Importante", "Menor")}
    partes = [f"Tu documento cumple {ap['Cumple']} de {len(res.cumplimiento)} apartados de la rúbrica"
              + (f"; {plural(ap['Parcial'], 'cumple', 'cumplen')} en parte" if ap["Parcial"] else "")
              + (f"; {plural(ap['No cumple'], 'no se cumple', 'no se cumplen')}" if ap["No cumple"] else "") + "."]
    if n["Crítico"]:
        partes.append(f"Hay {plural(n['Crítico'], 'incumplimiento', 'incumplimientos')} de la rúbrica por corregir.")
    graves = [h for h in hs if h.gravedad in ("Crítico", "Importante")][:6]
    if graves:
        partes.append("Prioridades: " + " ".join(f"({i}) {_primera_frase(h.problema)}"
                                                 for i, h in enumerate(graves, 1)))
    elif hs:
        partes.append("No se encontraron debilidades de fondo; quedan sugerencias de mejora de prioridad baja.")
    if not res.usado_ia:
        partes.append("La coherencia metodológica no se evaluó porque requiere la revisión profunda con IA.")
    res.resumen = " ".join(partes)
    tareas, vistas = [], set()
    for h in hs:
        t = (h.correccion or h.problema).strip()
        clave = t.lower()[:60]
        if t and clave not in vistas:
            vistas.add(clave)
            tareas.append((f"{h.apartado}: " if h.apartado else "") + t)
    res.tareas = tareas[:10]


def _fortalezas_automaticas(res: Resultado) -> list[str]:
    """Lo que el documento ya cumple según las revisiones exactas."""
    f = []
    ok = [c.apartado for c in res.cumplimiento if c.estado == "Cumple"]
    if ok:
        f.append(f"Cumple la extensión y los elementos esperados en {len(ok)} de {len(res.cumplimiento)} apartados "
                 f"de la rúbrica: {', '.join(ok)}.")
    info = res.referencias or {}
    if info.get("recientes_pct") is not None and info["recientes_pct"] >= 70:
        f.append(f"El {info['recientes_pct']} % de las fuentes es de los últimos 10 años (criterio adicional de "
                 "actualidad; no lo exige la rúbrica).")
    if info.get("total") and not info.get("citas_sin_referencia") and not info.get("referencias_sin_cita"):
        f.append("Todas las citas del texto aparecen en la lista de referencias, y todas las referencias están citadas.")
    verificados = sum(1 for e in (info.get("doi") or {}).values() if e.get("estado") == "verificado")
    if verificados:
        f.append(f"{plural(verificados, 'DOI verificado', 'DOI verificados')} en Crossref.")
    matriz = next((c for c in res.cumplimiento if c.clave == "operacionalizacion"), None)
    if matriz and matriz.estado == "Cumple":
        f.append("Incluye la matriz de operacionalización en forma de tabla, con sus columnas completas.")
    return f


def _estado_referencias(res: Resultado) -> None:
    for c in res.cumplimiento:
        if c.clave != "referencias" or c.estado == "No cumple":
            continue
        info = res.referencias
        if not info.get("total"):
            c.estado, c.observacion = "No cumple", "No se identificaron referencias en la lista"
            continue
        partes = [plural(info.get("total", 0), "referencia")]
        if info.get("recientes_pct") is not None:
            partes.append(f"{info['recientes_pct']} % de los últimos 10 años")
        partes.append(f"{info.get('con_doi', 0)} con DOI")
        graves = [h for h in res.hallazgos if h.apartado == "Referencias bibliográficas" and h.gravedad != "Menor"]
        if graves:
            c.estado = "Parcial"
            partes.append(plural(len(graves), "problema importante", "problemas importantes"))
        c.observacion = ". ".join(partes)


def _resumen_automatico(res: Resultado) -> None:
    n = {g: sum(1 for h in res.hallazgos if h.gravedad == g) for g in ("Crítico", "Importante", "Menor")}
    ok = sum(1 for c in res.cumplimiento if c.estado == "Cumple")
    res.resumen = (f"Revisión automática: {ok} de {len(res.cumplimiento)} apartados de la rúbrica cumplen. "
                   f"Se registraron {resumen_gravedad(n)} observaciones. La coherencia metodológica (problema, "
                   "pregunta, objetivos, variables e instrumentos) no se evaluó porque requiere la revisión profunda con IA.")
    res.tareas = [f"{h.apartado}: {h.correccion or h.problema}" for h in res.hallazgos_ordenados()
                  if h.gravedad in ("Crítico", "Importante")][:12]
