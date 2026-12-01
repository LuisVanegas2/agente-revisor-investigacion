"""Revisores en código: comprobaciones exactas que no necesitan IA."""
from __future__ import annotations

import re

from .modelos import Cumplimiento, Documento, Hallazgo, Seccion, contar_palabras, localizar, norm, recortar

VERBOS_POCO_VERIFICABLES = {"conocer", "comprender", "entender", "saber", "apreciar", "estudiar",
                            "familiarizarse", "profundizar", "explorar"}
NOTA = " (revisión por palabras clave: confírmala leyendo el texto)"


def revisar(doc: Documento, rubrica: dict) -> tuple[list[Cumplimiento], list[Hallazgo]]:
    cumpl: list[Cumplimiento] = []
    hall: list[Hallazgo] = []
    for ap in rubrica["apartados"]:
        sec = doc.seccion(ap["clave"])
        c, h = _revisar_apartado(doc, sec, ap)
        cumpl.append(c)
        hall.extend(h)
    hall.extend(_titulo(doc, rubrica))
    hall.extend(_objetivos(doc))
    hall.extend(_matriz(doc, rubrica))
    hall.extend(_tablas_figuras(doc))
    hall.extend(_naturaleza_muestreo(doc))
    hall.extend(_variable_vs_escala(doc))
    hall.extend(_estrategia_busqueda(doc))
    hall.extend(_manipular_no_experimental(doc))
    return cumpl, hall


# --------------------------------------------------------------- apartados
def _revisar_apartado(doc: Documento, sec: Seccion | None, ap: dict):
    nombre, clave = ap["nombre"], ap["clave"]
    rango = (ap["min"], ap["max"]) if ap.get("min") else None
    hall: list[Hallazgo] = []
    if sec is None:
        sev = "Crítico"
        hall.append(Hallazgo(sev, nombre, f"No se encontró el apartado «{nombre}».",
                             por_que="La rúbrica lo exige como apartado del documento.",
                             correccion=f"Agrega el apartado «{nombre}» con un encabezado claro (Título 1)."))
        return Cumplimiento(nombre, clave, None, None, rango, "No cumple", "No encontrado"), hall

    palabras, p_tabla = sec.palabras, sec.palabras_tablas
    estado, obs = "Cumple", []
    if rango:
        mn, mx = rango
        en_rango_texto = mn <= palabras <= mx
        en_rango_total = mn <= palabras + p_tabla <= mx
        if en_rango_texto:
            obs.append(f"{palabras} palabras (rango {mn}–{mx})")
        elif p_tabla and en_rango_total:
            obs.append(f"{palabras} palabras de texto, {palabras + p_tabla} con tablas (rango {mn}–{mx}): "
                       "cumple solo si el docente cuenta las tablas")
            estado = "Parcial"
            hall.append(Hallazgo("Menor", nombre, f"El texto solo tiene {palabras} palabras; el rango pedido es {mn}–{mx}.",
                                 evidencia=f"Con tablas: {palabras + p_tabla}",
                                 por_que="Si el docente cuenta solo el texto, el apartado queda corto.",
                                 correccion="Amplía la redacción para que el texto cumpla el rango sin depender de las tablas."))
        elif palabras < mn:
            estado = "Parcial" if palabras >= 0.7 * mn else "No cumple"
            obs.append(f"{palabras} palabras, faltan {mn - palabras} para el mínimo ({mn})")
            hall.append(Hallazgo("Importante", nombre, f"El apartado es más corto de lo pedido: {palabras} palabras (mínimo {mn}).",
                                 por_que="La rúbrica fija una extensión sugerida para cada apartado.",
                                 correccion="Desarrolla los elementos que falten (ver el detalle del apartado)."))
        elif doc.formato == "pdf":
            # En PDF el conteo incluye el texto de las tablas: un exceso no se puede afirmar.
            obs.append(f"{palabras} palabras en PDF, incluido el texto de tablas (rango {mn}–{mx}); "
                       "verifica la extensión con el .docx")
        else:
            estado = "Parcial"
            obs.append(f"{palabras} palabras, sobran {palabras - mx} sobre el máximo ({mx})")
            hall.append(Hallazgo("Menor", nombre, f"El apartado supera la extensión sugerida: {palabras} palabras (máximo {mx}).",
                                 por_que="Un apartado muy largo suele repetir contenido de otros.",
                                 correccion="Recorta repeticiones y detalles que ya están en otro apartado."))
    # elementos esperados
    texto = norm(sec.texto + " " + " ".join(t.titulo for t in sec.tablas))
    faltan = [et for et, rx in ap.get("elementos", []) if not re.search(rx, texto)]
    if faltan:
        estado = "Parcial" if estado == "Cumple" else estado
        obs.append("No se identificó: " + "; ".join(faltan))
        for et in faltan:
            sev = "Importante" if ap.get("obligatorio") or clave in ("planteamiento", "objetivos", "alcance") else "Menor"
            hall.append(Hallazgo(sev, nombre, f"No se identificó «{et}».",
                                 donde=sec.titulo,
                                 por_que="La rúbrica pide que el apartado desarrolle este elemento." ,
                                 correccion=f"Agrega o haz más visible «{et}» (con subtítulo si ayuda)." + NOTA))
    if clave in ("operacionalizacion",) and not sec.tablas:
        estado = "No cumple"
        obs.append("No hay matriz tabular")
        hall.append(Hallazgo("Crítico", nombre, "No se encontró la matriz de operacionalización en forma de tabla.",
                             por_que="La rúbrica pide una matriz tabular.",
                             correccion="Incluye una tabla con variable, definición, dimensión, indicador, instrumento y escala."))
    if clave == "referencias" and not sec.parrafos:
        estado = "No cumple"
    if clave == "marco_teorico" and not re.search(r"\(\s*[^()]*\d{4}", sec.texto):
        estado = "Parcial" if estado == "Cumple" else estado
        hall.append(Hallazgo("Importante", nombre, "El marco teórico casi no tiene citas con año.", donde=sec.titulo,
                             por_que="Debe apoyarse en autores y modelos.", correccion="Sustenta cada concepto con una fuente."))
    return Cumplimiento(nombre, clave, palabras, p_tabla, rango, estado, ". ".join(obs)), hall


# ------------------------------------------------------------------ título
def _titulo(doc: Documento, rubrica: dict) -> list[Hallazgo]:
    if not doc.titulo:
        return [Hallazgo("Menor", "Título", "No se pudo identificar el título en la portada.",
                         correccion="Asegúrate de que el título tenga el tamaño de letra más grande de la portada.")]
    n = contar_palabras(doc.titulo)
    mx = rubrica.get("titulo_max_palabras", 15)
    if n > mx:
        return [Hallazgo("Menor", "Título", f"El título tiene {n} palabras; conviene que no pase de {mx}.",
                         evidencia=recortar(doc.titulo), por_que="Un título largo pierde claridad.",
                         correccion="Déjalo con lo esencial: qué se hace y en qué contexto.")]
    return []


# --------------------------------------------------------------- objetivos
def _objetivos(doc: Documento) -> list[Hallazgo]:
    sec = doc.seccion("objetivos")
    if sec is None:
        return []
    A = "Objetivos"
    hall: list[Hallazgo] = []
    general, especificos, modo = [], [], None
    for p in sec.parrafos:
        t = norm(p.texto)
        if "objetivo general" in t and len(t) < 40:
            modo = "g"; continue
        if "objetivos especificos" in t and len(t) < 40:
            modo = "e"; continue
        if modo == "g":
            general.append(p.texto)
        elif modo == "e":
            especificos.append(p.texto)
    if not general or not especificos:
        return hall
    for tipo, lista in (("general", general[:1]), ("específico", especificos)):
        for o in lista:
            # Sin viñetas ni numeración al inicio («•», «-», «1.», «a)»), que en PDF llegan como texto.
            o_limpio = re.sub(r"^\s*([•●▪\-–*]|\d{1,2}[.)]|[a-z][.)])\s*", "", o)
            v = re.sub(r"[^a-z]", "", norm(o_limpio.split()[0])) if o_limpio.split() else ""
            if not re.search(r"(ar|er|ir|arse|erse|irse)$", v):
                hall.append(Hallazgo("Importante", A, f"Un objetivo {tipo} no empieza con verbo en infinitivo.",
                                     evidencia=recortar(o, 80), por_que="La rúbrica pide verbos en infinitivo.",
                                     correccion="Empieza con un verbo como Diseñar, Implementar, Evaluar, Identificar."))
            elif v in VERBOS_POCO_VERIFICABLES:
                hall.append(Hallazgo("Importante", A, f"El verbo «{v}» no permite verificar el resultado.",
                                     evidencia=recortar(o, 80), por_que="Los objetivos deben tener resultados verificables.",
                                     correccion="Usa un verbo medible: Identificar, Caracterizar, Evaluar, Implementar, Determinar."))
    # relación con las preguntas específicas del planteamiento
    plan = doc.seccion("planteamiento")
    if plan:
        n_preg, en_esp = 0, False
        for p in plan.parrafos:
            t = norm(p.texto)
            if "preguntas especificas" in t and len(t) < 40:
                en_esp = True; continue
            if en_esp and p.lista:
                n_preg += 1
            elif en_esp and not p.lista and n_preg:
                break
        if n_preg and n_preg != len(especificos):
            hall.append(Hallazgo("Menor", A, f"Hay {len(especificos)} objetivos específicos y {n_preg} preguntas específicas.",
                                 por_que="Cada pregunta específica debería tener un objetivo que la responda.",
                                 correccion="Alinea uno a uno las preguntas y los objetivos específicos."))
    return hall


# ------------------------------------------------------------------- matriz
def _matriz(doc: Documento, rubrica: dict) -> list[Hallazgo]:
    sec = doc.seccion("operacionalizacion")
    if sec is None or not sec.tablas:
        return []
    A = "Operacionalización de variables"
    tabla = max(sec.tablas, key=lambda t: len(t.filas))
    cab = [norm(c) for c in tabla.filas[0]] if tabla.filas else []
    hall = []
    idx = {}
    for nombre, rx in rubrica["columnas_matriz"]:
        pos = next((i for i, c in enumerate(cab) if re.search(rx, c)), None)
        if pos is None:
            hall.append(Hallazgo("Crítico", A, f"A la matriz le falta la columna «{nombre}».",
                                 donde=tabla.titulo, por_que="La rúbrica pide dimensiones, indicadores, técnicas, instrumentos y escalas.",
                                 correccion=f"Agrega la columna «{nombre}»."))
        else:
            idx[nombre] = pos
    # En PDF las celdas combinadas se leen como vacías: ahí no se puede afirmar que falte el contenido.
    filas_revisar = [] if doc.formato == "pdf" else tabla.filas[1:]
    for n, fila in enumerate(filas_revisar, start=2):
        for nombre, pos in idx.items():
            if pos >= len(fila) or not fila[pos].strip():
                hall.append(Hallazgo("Importante", A, f"Fila {n} de la matriz sin «{nombre}».",
                                     donde=tabla.titulo, correccion="Completa la celda."))
    # variables: ¿todas las variables del documento aparecen en la matriz?
    var = doc.seccion("variables")
    if var and "Variable" in idx:
        en_matriz = norm(" ".join(f[idx["Variable"]] for f in tabla.filas[1:] if idx["Variable"] < len(f)))
        for p in var.parrafos:
            m = re.match(r"^(.{5,90}?)\s*\((variable )?(independiente|dependiente)\)", p.texto, re.I)
            if m and norm(m.group(1))[:25] not in en_matriz:
                hall.append(Hallazgo("Importante", A, f"La variable «{m.group(1)[:50]}» no aparece en la matriz.",
                                     correccion="Toda variable definida debe tener dimensiones e indicadores en la matriz."))
    return hall


# --------------------------------------------------------- tablas y figuras
def _tablas_figuras(doc: Documento) -> list[Hallazgo]:
    hall = []
    captions = {(k, n) for k, n, _ in doc.captions}
    texto = []
    caps_texto = {c[2] for c in doc.captions}
    for s in doc.secciones:
        for p in s.parrafos:
            if p.texto not in caps_texto:
                texto.append(p.texto)
    cuerpo = " ".join(texto)
    mencionadas = {(m.group(1).capitalize(), int(m.group(2))) for m in re.finditer(r"\b(Tabla|Figura)\s+(\d+)\b", cuerpo)}
    for k, n in sorted(captions - mencionadas):
        hall.append(Hallazgo("Menor", "Formato", f"{k} {n} no se menciona en el texto.",
                             por_que="APA 7 pide que toda tabla y figura se mencione en el texto.",
                             correccion=f"Menciona la {k.lower()} {n} donde se explica su contenido."))
    for k, n in sorted(mencionadas - captions):
        hall.append(Hallazgo("Menor", "Formato", f"El texto menciona {k} {n}, pero no se encontró su título.",
                             correccion="Agrega el título numerado o corrige el número."))
    for tipo in ("Tabla", "Figura"):
        nums = sorted(n for k, n, _ in doc.captions if k == tipo)
        if nums and nums != list(range(1, len(nums) + 1)):
            hall.append(Hallazgo("Menor", "Formato", f"La numeración de {tipo.lower()}s no es consecutiva: {nums}.",
                                 correccion="Numera en orden de aparición."))
    return hall


# ------------------------------------------------ muestreo mal nombrado
def _naturaleza_muestreo(doc: Documento) -> list[Hallazgo]:
    sec = doc.seccion("met_investigacion")
    if sec is None:
        return []
    t = norm(sec.texto)
    hall = []
    if re.search(r"conveniencia", t) and re.search(r"(muestra|muestreo) probabilistic", t) and "no probabilistic" not in t:
        hall.append(Hallazgo("Importante", "Metodología de investigación", eslabon="Enfoque y diseño → técnicas",
                             problema="El muestreo por conveniencia es no probabilístico y aquí se llama probabilístico.",
                             por_que="Es una contradicción metodológica básica.",
                             correccion="Corrige el tipo de muestreo y evita calcular un error de muestreo."))
    if re.search(r"explicativ", t) and not re.search(r"(hipotesis|causa|experiment)", t.replace("no experimental", "")):
        hall.append(Hallazgo("Importante", "Metodología de investigación",
                             "Se declara un alcance explicativo, pero no se ven hipótesis, causas o diseño que lo sostengan." + NOTA,
                             correccion="Verifica que el alcance corresponda a lo que se hace (descriptivo, correlacional, explicativo)."))
    return hall



# ------------------------------------------- lista de comprobación: reglas generales
ESCALAS_NUMERICAS = r"(%|porcentaje|minutos|segundos|horas|tiempo promedio|puntaje de 0 a 100|0 a 100|razon|intervalo)"


def _variable_vs_escala(doc: Documento) -> list[Hallazgo]:
    """(a) Variable clasificada como cualitativa (no ordinal) cuyos indicadores usan escalas de razón o intervalo."""
    hall, vistas = [], set()
    for t in doc.tablas:
        cab = [norm(c) for c in (t.filas[0] if t.filas else [])]
        for f in t.filas[1:]:
            celdas = [norm(c) for c in f]
            i_nat = next((i for i, c in enumerate(celdas[1:], 1) if re.fullmatch(r"cualitativa(\s*\(.*\))?", c)), None)
            if i_nat is None or "ordinal" in celdas[i_nat]:
                continue
            nombre = re.sub(r"^variable (in)?dependiente:\s*", "", celdas[0])[:30].strip()
            if len(nombre) < 6 or nombre in vistas:
                continue
            escalas = [g[-1] for t2 in doc.tablas for g in t2.filas[1:] if g
                       and nombre in re.sub(r"^variable (in)?dependiente:\s*", "", norm(g[0]))
                       and re.search(ESCALAS_NUMERICAS, norm(g[-1]))]
            if not escalas:
                continue
            vistas.add(nombre)
            col = cab[i_nat] if i_nat < len(cab) else "naturaleza"
            ubic = (t.titulo.split(".")[0] if t.titulo else "Tabla de variables")
            hall.append(Hallazgo(
                "Importante", "Variables / Operacionalización",
                f"La variable «{recortar(f[0], 60)}» se clasifica como cualitativa, pero sus indicadores se miden con "
                "escalas numéricas.", evidencia=f"{ubic}, fila «{recortar(f[0], 60)}» (columna «{col}»): «{f[i_nat]}»",
                casos=[recortar(e, 70) for e in dict.fromkeys(escalas)][:4], eslabon="Variables → indicadores",
                por_que="La naturaleza de la variable debe coincidir con la forma en que se mide (escala de sus indicadores).",
                correccion="Corrige la naturaleza de la variable (por ejemplo, cuantitativa o mixta) o ajusta sus indicadores."))
    return hall


def _estrategia_busqueda(doc: Documento) -> list[Hallazgo]:
    """(e) Se afirma que no hay estudios previos sin describir cómo se buscaron."""
    sec = doc.seccion("estado_arte")
    if sec is None:
        return []
    m = re.search(r"no se (encontr|identific|hall)\w* (ningun|ninguna|estudios?|trabajos?|investigacion)[^.]{0,80}", norm(sec.texto))
    # Solo donde se describe la revisión de literatura (no la base de datos del sistema ni las referencias).
    donde = " ".join(norm(x.texto) for x in doc.secciones if x.clave in ("estado_arte", "introduccion", "met_investigacion", "marco_teorico"))
    if not m or re.search(r"(estrategia|ecuacion|cadena|terminos|criterios) de busqueda|la busqueda (se hizo|se realizo)|"
                          r"busqueda (bibliografica|sistematica|en (las )?bases)|bases de datos (bibliograf|academic|cientific|"
                          r"como|de (articulos|revistas))|en las bases de datos|palabras clave|descriptores|scopus|scielo|"
                          r"web of science|ieee xplore|acm digital|google (scholar|academico)|"
                          r"criterios de (inclusion|exclusion)|redalyc|dialnet|se (consultaron|revisaron) (las )?"
                          r"(bases|revistas|repositorios)", donde):
        return []
    return [Hallazgo("Importante", "Estado del arte",
                     "Afirmas que no se encontraron estudios previos, pero no describes la estrategia de búsqueda.",
                     evidencia=localizar(doc, re.escape(m.group(0)[:40]), ("estado_arte",)) or recortar(m.group(0), 110),
                     por_que="Sin bases de datos, palabras clave, años y criterios de inclusión, la brecha no se puede verificar.",
                     correccion="Describe en pocas líneas cómo buscaste: bases consultadas, palabras clave, años y criterios.")]


def _manipular_no_experimental(doc: Documento) -> list[Hallazgo]:
    """(g) Términos experimentales («manipular») en un diseño no experimental (sin contar las negaciones)."""
    texto = norm(doc.texto_completo + " " + " ".join(" ".join(c for f in t.filas for c in f) for t in doc.tablas))
    if "no experimental" not in texto:
        return []
    for m in re.finditer(r"manipul\w*", texto):
        antes = texto[max(0, m.start() - 25):m.start()]
        if re.search(r"\b(no|ni|sin|ningun\w*)\b[^.]*$", antes):
            continue  # «no se manipulan variables» es correcto
        return [Hallazgo("Menor", "Coherencia del diseño",
                         "Se usa un término experimental («manipular») en un diseño no experimental.",
                         evidencia=localizar(doc, _patron_frase(texto, m.start(), m.end())) or
                                   recortar(texto[max(0, m.start() - 40):m.end() + 40], 110),
                         eslabon="Enfoque y diseño → técnicas",
                         por_que="En un diseño no experimental no se manipulan variables; el término confunde el diseño.",
                         correccion="Reemplázalo por «qué se medirá» o «qué se observará».")]
    return []


def _patron_frase(texto_norm: str, inicio: int, fin: int) -> str:
    """Patrón con unas palabras alrededor de una coincidencia, para ubicar ESA aparición en el texto original."""
    # Solo la frase donde está la palabra (desde el último signo de puntuación), para no pasar a la celda vecina.
    a = max(texto_norm.rfind(ch, 0, inicio) for ch in ".?¿!;:") + 1
    a = max(a, inicio - 40)
    fines = [i for i in (texto_norm.find(ch, fin) for ch in ".?!;:") if i >= 0]
    b = min(fines + [fin + 30])
    palabras = re.findall(r"[a-z0-9ñ]+", texto_norm[a:b])
    return r"\W+".join(re.escape(x) for x in palabras)
