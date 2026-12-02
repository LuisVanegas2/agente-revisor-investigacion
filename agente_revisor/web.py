"""Interfaz web local, solo con la librería estándar: sube un archivo y recibe el informe."""
from __future__ import annotations

import base64
import hmac
import html
import os
import secrets
import tempfile
import threading
import time
import webbrowser
from collections import OrderedDict
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from . import informe
from .config import cargar_rubrica
from .pipeline import revisar
from .proveedores import detectar

LIMITE_BYTES = 25 * 1024 * 1024
MAX_INFORMES = 30
_informes: "OrderedDict[str, tuple[str, bytes]]" = OrderedDict()  # token -> (nombre, docx)
_candado = threading.Lock()
_uso: dict[str, list[float]] = {}  # ip -> momentos de las revisiones de la última hora (límite por persona)

ESTILO = """
:root{--fondo:#f4f7fa;--tarjeta:#fff;--texto:#1b2733;--suave:#5b6b7b;--borde:#d5dee7;--acento:#2e8b7a;--acento2:#246f61}
*{box-sizing:border-box}body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--fondo);color:var(--texto)}
header{background:#17324d;color:#fff;padding:1.4rem 1rem}header .c{max-width:760px;margin:auto}
header h1{margin:0;font-size:1.6rem}header p{margin:.35rem 0 0;color:#c9d6e3}
main{max-width:760px;margin:1.5rem auto;padding:0 1rem}
.tarjeta{background:var(--tarjeta);border:1px solid var(--borde);border-radius:14px;padding:1.4rem;margin-bottom:1.2rem}
.zona{display:block;border:2px dashed #9fb3c6;border-radius:12px;padding:1.6rem;text-align:center;cursor:pointer;transition:.15s}
.zona:hover,.zona.sobre{background:#eef6f4;border-color:var(--acento)}
.zona input{display:none}.zona b{display:block;font-size:1.05rem;margin-bottom:.3rem}.zona span{color:var(--suave)}
.opciones label{display:flex;gap:.5rem;align-items:center}#nombre{margin-top:.6rem;color:var(--acento2);font-weight:600}
.opciones{margin:1rem 0;display:grid;gap:.4rem}
button{background:var(--acento);color:#fff;border:0;padding:.8rem 1.4rem;border-radius:10px;font-size:1rem;cursor:pointer;width:100%}
button:hover{background:var(--acento2)}button:disabled{background:#9fb3c6;cursor:wait}
#espera{display:none;margin-top:1rem;text-align:center;color:var(--suave)}
.giro{width:28px;height:28px;border:3px solid #cfe3de;border-top-color:var(--acento);border-radius:50%;margin:0 auto .5rem;animation:g 1s linear infinite}
@keyframes g{to{transform:rotate(360deg)}}
.aviso{background:#fff7e0;padding:.7rem;border-radius:8px}
ul.revisa{columns:2;padding-left:1.1rem;margin:.4rem 0;color:var(--suave);font-size:.93rem}
@media (max-width:600px){ul.revisa{columns:1}}
footer{text-align:center;color:var(--suave);font-size:.85rem;margin:2rem 0}
"""

PAGINA = """<!doctype html><html lang="es"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Agente revisor de investigación</title>
<style>{estilo}</style>
<header><div class="c"><h1>Agente revisor de investigación</h1>
<p>{asignatura} · revisión metodológica según la rúbrica del curso</p></div></header>
<main>
{aviso}
<form class="tarjeta" method="post" action="/revisar" enctype="multipart/form-data" id="f">
<label class="zona" id="zona"><input type="file" name="archivo" id="archivo" accept=".docx,.pdf" required>
<b>Selecciona o arrastra aquí el proyecto</b><span>Formatos: Word (.docx) o PDF</span>
<div id="nombre"></div></label>
<div class="opciones">
<label><input type="checkbox" name="ia" value="1" {ia}> Revisión profunda con IA (coherencia y metodología)</label>
<label><input type="checkbox" name="doi" value="1" checked> Verificar DOI de las referencias</label></div>
<button id="b">Revisar proyecto</button>
<div id="espera"><div class="giro"></div>Analizando el documento… <span id="seg">0</span> s<br>
<small>La revisión con IA suele tardar entre 1 y 6 minutos; no cierres esta página.</small></div>
</form>
<div class="tarjeta"><b>Qué revisa</b>
<ul class="revisa">
<li>Apartados de la rúbrica y extensión</li><li>Cadena título → problema → pregunta → objetivos</li>
<li>Variables, dimensiones e indicadores</li><li>Matriz de operacionalización</li>
<li>Enfoque, tipo, alcance y diseño</li><li>Población, muestra y muestreo</li>
<li>Técnicas, instrumentos y validación</li><li>Scrum, pruebas y herramientas</li>
<li>Citas y referencias APA 7</li><li>Antigüedad de fuentes y DOI</li>
<li>Datos o avances sin sustento</li><li>Ética y tratamiento de datos</li></ul></div>
<footer>Las observaciones son una guía de mejora; no reemplazan el criterio del docente.</footer>
</main>
<script>
const a=document.getElementById('archivo'),z=document.getElementById('zona'),n=document.getElementById('nombre');
a.addEventListener('change',()=>{{n.textContent=a.files.length?a.files[0].name:''}});
['dragover','dragenter'].forEach(e=>z.addEventListener(e,v=>{{v.preventDefault();z.classList.add('sobre')}}));
['dragleave','drop'].forEach(e=>z.addEventListener(e,v=>{{v.preventDefault();z.classList.remove('sobre')}}));
z.addEventListener('drop',v=>{{if(v.dataTransfer.files.length){{a.files=v.dataTransfer.files;n.textContent=a.files[0].name}}}});
document.getElementById('f').addEventListener('submit',()=>{{
 document.getElementById('b').disabled=true;document.getElementById('espera').style.display='block';
 const t0=Date.now();setInterval(()=>{{document.getElementById('seg').textContent=Math.round((Date.now()-t0)/1000)}},1000)}});
</script></html>"""

BARRA = """<style>.barra{{position:sticky;top:0;background:#17324d;padding:.6rem 1rem;display:flex;gap:.5rem;flex-wrap:wrap;
justify-content:center;margin:0;z-index:5}}.barra a{{background:#2e8b7a;color:#fff;text-decoration:none;
padding:.5rem .9rem;border-radius:8px;font-size:.92rem}}.barra a.sec{{background:#3c5872}}
@media print{{.barra{{display:none}}}}@media (max-width:640px){{.barra{{gap:.3rem;padding:.4rem}}.barra a{{padding:.35rem .6rem;font-size:.8rem}}}}</style>
<div class="barra"><a href="/descargar/{token}">Descargar en Word</a>
<a class="sec" href="#" onclick="window.print();return false">Imprimir / guardar PDF</a>
<a class="sec" href="/">Revisar otro proyecto</a></div>"""


def _guardar_informe(nombre: str, datos: bytes) -> str:
    token = secrets.token_urlsafe(12)
    with _candado:
        _informes[token] = (nombre, datos)
        while len(_informes) > MAX_INFORMES:
            _informes.popitem(last=False)
    return token


def _error(mensaje: str) -> str:
    return PAGINA.format(estilo=ESTILO, asignatura="Revisión", ia="disabled",
                         aviso=f"<p class='aviso'>⚠️ {html.escape(mensaje)}</p>")


class Manejador(BaseHTTPRequestHandler):
    def log_message(self, formato, *args):  # no llenar la ventana con cada petición
        pass

    def _enviar(self, codigo: int, cuerpo: str | bytes, tipo: str = "text/html; charset=utf-8",
                extra: dict | None = None) -> None:
        datos = cuerpo.encode("utf-8") if isinstance(cuerpo, str) else cuerpo
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(datos)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(datos)

    # ------------------------------------------------ acceso (para publicarlo en la nube)
    def _autorizado(self) -> bool:
        """Si AGENTE_CLAVE_ACCESO está definida, pide esa contraseña (autenticación básica del navegador)."""
        clave = os.environ.get("AGENTE_CLAVE_ACCESO", "")
        if not clave:
            return True
        cab = self.headers.get("Authorization", "")
        if cab.startswith("Basic "):
            try:
                _, _, dada = base64.b64decode(cab[6:]).decode("utf-8").partition(":")
                if hmac.compare_digest(dada.encode(), clave.encode()):
                    return True
            except Exception:
                pass
        self._descartar_cuerpo()
        self._enviar(401, _error("Se necesita la contraseña de acceso."),
                     extra={"WWW-Authenticate": 'Basic realm="Agente revisor", charset="UTF-8"'})
        return False

    def _descartar_cuerpo(self) -> None:
        """Lee y descarta el cuerpo de un POST que se va a rechazar. Si es demasiado grande para leerlo,
        se cierra la conexión después de responder."""
        if self.command != "POST":
            return
        try:
            pendiente = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            pendiente = 0
        if pendiente > 2 * LIMITE_BYTES:
            self.close_connection = True
            return
        while pendiente > 0:
            trozo = self.rfile.read(min(pendiente, 1024 * 1024))
            if not trozo:
                break
            pendiente -= len(trozo)

    def _ip(self) -> str:
        reenviada = self.headers.get("X-Forwarded-For", "")
        return reenviada.split(",")[0].strip() if reenviada else self.client_address[0]

    def _dentro_del_limite(self) -> bool:
        """AGENTE_LIMITE_POR_HORA: máximo de revisiones por persona (IP) por hora; 0 o vacío = sin límite."""
        try:
            limite = int(os.environ.get("AGENTE_LIMITE_POR_HORA", "0") or 0)
        except ValueError:
            limite = 0
        if limite <= 0:
            return True
        ahora, ip = time.time(), self._ip()
        with _candado:
            marcas = [t for t in _uso.get(ip, []) if ahora - t < 3600]
            if len(marcas) >= limite:
                _uso[ip] = marcas
                return False
            _uso[ip] = marcas + [ahora]
        return True

    def do_GET(self):  # noqa: N802
        if self.path == "/salud":  # comprobación de vida para el servicio en la nube (sin contraseña)
            return self._enviar(200, "ok", "text/plain; charset=utf-8")
        if not self._autorizado():
            return
        if self.path.startswith("/descargar/"):
            with _candado:
                item = _informes.get(self.path.rsplit("/", 1)[-1])
            if not item:
                return self._enviar(404, _error("El informe ya no está disponible. Vuelve a revisar el proyecto."))
            nombre, datos = item
            return self._enviar(200, datos, "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(nombre)}"})
        if self.path not in ("/", "/index.html"):
            return self._enviar(404, _error("Página no encontrada."))
        hay_ia = detectar() is not None
        aviso = ("" if hay_ia else "<p class='aviso'>La revisión profunda con IA no está configurada aquí: "
                 "se harán solo las revisiones automáticas.</p>")
        if os.environ.get("AGENTE_EN_LA_NUBE"):
            aviso += ("<p class='aviso'>Privacidad: para el análisis con IA, el texto del documento se envía a un "
                      "proveedor de IA. Los archivos no se guardan en el servidor; los informes se conservan en "
                      "memoria solo para descargarlos y se borran al reiniciar. No subas trabajos de otras personas "
                      "sin su permiso.</p>")
        self._enviar(200, PAGINA.format(estilo=ESTILO, asignatura=html.escape(cargar_rubrica().get("asignatura", "")),
                                        aviso=aviso, ia="checked" if hay_ia else "disabled"))

    def do_POST(self):  # noqa: N802
        if not self._autorizado():
            return
        # En cada rechazo se lee primero lo que envió el navegador; si no, puede ver la conexión cortada
        # (sobre todo en Windows) en lugar del mensaje de error.
        if self.path != "/revisar":
            self._descartar_cuerpo()
            return self._enviar(404, _error("Página no encontrada."))
        if not self._dentro_del_limite():
            self._descartar_cuerpo()
            return self._enviar(429, _error("Llegaste al límite de revisiones por hora. Intenta más tarde."))
        largo = int(self.headers.get("Content-Length", 0))
        if largo > LIMITE_BYTES:
            self._descartar_cuerpo()
            return self._enviar(413, _error("El archivo es demasiado grande (máximo 25 MB)."))
        cuerpo = self.rfile.read(largo)
        msg = BytesParser(policy=default).parsebytes(
            b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + cuerpo)
        archivo, usar_ia, doi, crono = None, False, False, None
        for parte in msg.iter_parts():
            nombre = parte.get_param("name", header="content-disposition")
            if nombre == "archivo":
                archivo = (parte.get_filename() or "", parte.get_payload(decode=True))
            elif nombre == "cronograma":
                datos_c = parte.get_payload(decode=True)
                if datos_c and parte.get_filename():
                    crono = (parte.get_filename(), datos_c)
            elif nombre == "ia":
                usar_ia = True
            elif nombre == "doi":
                doi = True
        if not archivo or not archivo[1]:
            return self._enviar(400, _error("No se recibió ningún archivo."))
        ext = Path(archivo[0]).suffix.lower()
        if ext == ".doc":
            return self._enviar(400, _error("El archivo es .doc (Word antiguo). Ábrelo en Word y guárdalo como .docx."))
        if ext not in (".docx", ".pdf"):
            return self._enviar(400, _error("Formato no soportado: usa .docx o .pdf."))
        t0 = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            ruta = Path(tmp) / ("documento" + ext)
            ruta.write_bytes(archivo[1])
            ruta_c = None
            if crono:
                if Path(crono[0]).suffix.lower() != ".xlsx":
                    return self._enviar(400, _error("El cronograma debe ser un archivo de Excel (.xlsx)."))
                ruta_c = Path(tmp) / "cronograma.xlsx"
                ruta_c.write_bytes(crono[1])
            try:
                res = revisar(str(ruta), usar_ia=usar_ia, verificar_doi=doi, cronograma=str(ruta_c) if ruta_c else None)
                if res.cronograma.get("estado") != "no_adjunto" and ruta_c:
                    res.cronograma["archivo"] = Path(crono[0]).name
                res.documento.archivo = Path(archivo[0]).name
                ruta_docx = Path(tmp) / "informe.docx"
                informe.a_docx(res, str(ruta_docx))
                datos_docx = ruta_docx.read_bytes()
            except Exception as e:  # el archivo puede estar dañado o protegido
                return self._enviar(500, _error(f"No se pudo leer el archivo ({type(e).__name__}). "
                                                "Comprueba que no esté dañado ni protegido con contraseña."))
        token = _guardar_informe(f"Informe_{Path(archivo[0]).stem}.docx", datos_docx)
        pagina = informe.a_html(res).replace("<body>", "<body>" + BARRA.format(token=token), 1)
        pagina = pagina.replace("</body>", f"<p style='color:#5b6b7b;font-size:.85rem'>Tiempo de revisión: "
                                           f"{time.time() - t0:.0f} s</p></body>", 1)
        self._enviar(200, pagina)


class _Servidor(ThreadingHTTPServer):
    """En Windows, SO_REUSEADDR deja que dos programas escuchen en el mismo puerto y el navegador puede
    acabar en una copia vieja del agente. Allí se pide el puerto en exclusiva para que, si está ocupado,
    se pruebe el siguiente."""
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        import socket
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def servir(puerto: int = 8000, abrir_navegador: bool = False, host: str = "127.0.0.1") -> None:
    """Abre la interfaz. En la nube se usa host «0.0.0.0» y el puerto que asigna el servicio (variable PORT)."""
    from .proveedores import configurar_registro
    configurar_registro()
    srv = None
    intentos = range(puerto, puerto + 1) if host != "127.0.0.1" else range(puerto, puerto + 20)
    for p in intentos:  # en el PC, si el puerto está ocupado, prueba el siguiente
        try:
            srv = _Servidor((host, p), Manejador)
            break
        except OSError:
            continue
    if srv is None:
        raise SystemExit(f"No hay puertos libres a partir de {puerto}.")
    url = f"http://{'127.0.0.1' if host in ('127.0.0.1', '0.0.0.0') else host}:{srv.server_address[1]}"
    print(f"Agente revisor de investigación abierto en {url}", flush=True)
    if host == "127.0.0.1":
        print("Deja esta ventana abierta mientras lo usas. Para salir, ciérrala o pulsa Ctrl+C.", flush=True)
    if abrir_navegador:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
