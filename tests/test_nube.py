"""Pruebas de las opciones para publicar el agente en la nube (contraseña, límite, salud, privacidad)."""
import base64
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer
from pathlib import Path

import pytest

from agente_revisor import web

DOC = Path(__file__).parent / "ejemplos" / "avance2.docx"


@pytest.fixture()
def servidor(monkeypatch):
    monkeypatch.setattr(web, "_uso", {})
    srv = HTTPServer(("127.0.0.1", 0), web.Manejador)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _get(url, clave=None):
    req = urllib.request.Request(url)
    if clave is not None:
        req.add_header("Authorization", "Basic " + base64.b64encode(f"x:{clave}".encode()).decode())
    try:
        r = urllib.request.urlopen(req)
        return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def _post(url, clave=None):
    lim = "XXlimiteXX"
    cuerpo = (f"--{lim}\r\nContent-Disposition: form-data; name=\"archivo\"; filename=\"p.docx\"\r\n"
              "Content-Type: application/octet-stream\r\n\r\n").encode() + DOC.read_bytes() + f"\r\n--{lim}--\r\n".encode()
    req = urllib.request.Request(url + "/revisar", data=cuerpo, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={lim}"})
    if clave is not None:
        req.add_header("Authorization", "Basic " + base64.b64encode(f"x:{clave}".encode()).decode())
    try:
        return urllib.request.urlopen(req).status
    except urllib.error.HTTPError as e:
        return e.code


def test_salud_siempre_responde(servidor, monkeypatch):
    monkeypatch.setenv("AGENTE_CLAVE_ACCESO", "secreta")
    assert _get(servidor + "/salud") == (200, "ok")


def test_sin_clave_configurada_no_pide_contrasena(servidor, monkeypatch):
    monkeypatch.delenv("AGENTE_CLAVE_ACCESO", raising=False)
    assert _get(servidor + "/")[0] == 200


def test_con_clave_pide_contrasena(servidor, monkeypatch):
    monkeypatch.setenv("AGENTE_CLAVE_ACCESO", "secreta")
    assert _get(servidor + "/")[0] == 401
    assert _get(servidor + "/", "otra")[0] == 401
    assert _get(servidor + "/", "secreta")[0] == 200
    assert _post(servidor) == 401
    assert _post(servidor, "secreta") == 200


def test_limite_de_revisiones_por_hora(servidor, monkeypatch):
    monkeypatch.delenv("AGENTE_CLAVE_ACCESO", raising=False)
    monkeypatch.setenv("AGENTE_LIMITE_POR_HORA", "2")
    assert [_post(servidor) for _ in range(3)] == [200, 200, 429]


def test_aviso_de_privacidad_en_la_nube(servidor, monkeypatch):
    monkeypatch.delenv("AGENTE_CLAVE_ACCESO", raising=False)
    assert "Privacidad" not in _get(servidor + "/")[1]
    monkeypatch.setenv("AGENTE_EN_LA_NUBE", "1")
    assert "Privacidad" in _get(servidor + "/")[1]


def test_no_comparte_puerto_ocupado_con_otra_copia():
    """En Windows, dos servidores podían escuchar en el mismo puerto y el navegador caía en una copia vieja."""
    from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
    viejo = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    try:
        with pytest.raises(OSError):
            web._Servidor(("127.0.0.1", viejo.server_address[1]), web.Manejador)
    finally:
        viejo.server_close()
