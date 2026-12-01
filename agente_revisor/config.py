"""Carga de la rúbrica. Se puede editar rubrica.json sin tocar el código."""
from __future__ import annotations

import json
import os
from pathlib import Path

AQUI = Path(__file__).parent
MODELO_POR_DEFECTO = os.environ.get("AGENTE_MODELO", "claude-sonnet-5-5")


def cargar_rubrica(ruta: str | os.PathLike | None = None) -> dict:
    ruta = Path(ruta) if ruta else AQUI / "rubrica.json"
    with open(ruta, encoding="utf-8") as f:
        return json.load(f)


def cargar_prompt() -> str:
    prompt = (AQUI / "prompt_sistema.md").read_text(encoding="utf-8")
    criterios = AQUI / "rubrica_criterios.md"
    if criterios.exists():
        prompt += "\n\n" + criterios.read_text(encoding="utf-8")
    temas = AQUI / "temas_clase.md"
    if temas.exists():
        prompt += "\n\n" + temas.read_text(encoding="utf-8")
    return prompt
