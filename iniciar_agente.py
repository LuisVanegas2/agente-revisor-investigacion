"""Punto de entrada del programa: abre la interfaz del agente en el navegador."""
import sys

from agente_revisor.web import servir

if __name__ == "__main__":
    try:
        servir(8000, abrir_navegador=True)
    except SystemExit as e:
        print(e)
        input("Pulsa Enter para cerrar...")
        sys.exit(1)
