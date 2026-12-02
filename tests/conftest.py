import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest


@pytest.fixture(autouse=True)
def _sin_memoria_de_modelos():
    """Cada prueba empieza sin modelos marcados como caídos."""
    from agente_revisor import proveedores
    proveedores._modelo_caido.clear()
    yield
    proveedores._modelo_caido.clear()
