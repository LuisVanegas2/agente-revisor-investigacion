"""Uso: python -m agente_revisor documento.docx [opciones]"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import informe
from .pipeline import revisar
from .modelos import resumen_gravedad
from .proveedores import PROVEEDORES, configurar_registro, detectar


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="agente_revisor",
                                 description="Revisa un proyecto de investigación (.docx o .pdf) contra la rúbrica.")
    ap.add_argument("documento", nargs="?", help="Ruta del .docx o .pdf a revisar")
    ap.add_argument("--sin-ia", action="store_true", help="Solo revisiones automáticas (no necesita clave de API)")
    ap.add_argument("--sin-doi", action="store_true", help="No verificar DOI en Crossref")
    ap.add_argument("--sin-auditoria", action="store_true",
                    help="No hacer la segunda revisión que intenta refutar los hallazgos (más rápido)")
    ap.add_argument("--cronograma", help="(Opcional) Cronograma del proyecto en .xlsx para revisarlo junto con el documento")
    ap.add_argument("--salida", help="Prefijo de los archivos de salida (por defecto: informe_<nombre>)")
    ap.add_argument("--formatos", default="md,docx", help="Lista separada por comas: md, docx, html")
    # Opciones internas de prueba: el motor de IA se configura en config_ia.json.
    ap.add_argument("--modelo", help=argparse.SUPPRESS)
    ap.add_argument("--proveedor", choices=PROVEEDORES, help=argparse.SUPPRESS)
    ap.add_argument("--web", action="store_true", help="Abrir la interfaz web local")
    ap.add_argument("--puerto", type=int, default=int(os.environ.get("PORT", 8000)),
                    help="Puerto de la web (por defecto 8000, o la variable PORT en la nube)")
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"),
                    help="Dirección de escucha: 127.0.0.1 en el PC; 0.0.0.0 en un servidor o contenedor")
    a = ap.parse_args(argv)
    configurar_registro()

    if a.web:
        from .web import servir
        servir(a.puerto, host=a.host)
        return 0
    if not a.documento:
        ap.error("Indica el documento a revisar, o usa --web")
    ruta = Path(a.documento)
    if not ruta.exists():
        print(f"No existe el archivo: {ruta}", file=sys.stderr)
        return 2

    prov = None if a.sin_ia else (a.proveedor or detectar())
    print(f"Revisando {ruta.name}" + (" con IA" if prov else " sin IA") + "...")
    if ruta.suffix.lower() not in (".docx", ".pdf"):
        print("Formato no soportado: usa .docx o .pdf (si es .doc, guárdalo como .docx en Word).", file=sys.stderr)
        return 2
    if a.cronograma and (not Path(a.cronograma).exists() or Path(a.cronograma).suffix.lower() != ".xlsx"):
        print("El cronograma debe ser un archivo .xlsx existente.", file=sys.stderr)
        return 2
    try:
        res = revisar(str(ruta), usar_ia=not a.sin_ia, verificar_doi=not a.sin_doi, modelo=a.modelo, proveedor=prov,
                      auditoria=False if a.sin_auditoria else None, cronograma=a.cronograma)
    except Exception as e:  # archivo dañado o protegido
        print(f"No se pudo leer el archivo ({type(e).__name__}). Comprueba que no esté dañado ni protegido.",
              file=sys.stderr)
        return 2
    base = a.salida or f"informe_{ruta.stem}"
    formatos = {f.strip() for f in a.formatos.split(",")}
    if "md" in formatos:
        Path(base + ".md").write_text(informe.a_markdown(res), encoding="utf-8")
    if "html" in formatos:
        Path(base + ".html").write_text(informe.a_html(res), encoding="utf-8")
    if "docx" in formatos:
        informe.a_docx(res, base + ".docx")
    for av in res.avisos:
        print("Aviso:", av)
    n = {g: sum(1 for h in res.hallazgos if h.gravedad == g) for g in ("Crítico", "Importante", "Menor")}
    print(f"Listo. Hallazgos: {resumen_gravedad(n)}.")
    print("Archivos:", ", ".join(f"{base}.{f}" for f in sorted(formatos)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
