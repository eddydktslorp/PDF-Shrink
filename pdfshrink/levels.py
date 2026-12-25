"""Niveles de compresión (presets).

Cada nivel decide dos cosas para las imágenes (el texto y los vectores nunca se tocan):
  • a qué resolución (ppp) se reducen las que son más grandes de lo necesario;
  • qué rango de calidad JPEG puede usar el buscador, y qué fidelidad mínima (PSNR, en dB)
    debe cumplir CADA imagen respecto a su versión de referencia.
Si una imagen no cumple la fidelidad ni con la calidad máxima del nivel, se deja como está.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Level:
    key: str
    label: str
    desc: str
    lossy: bool = False
    dpi: int = 0        # resolución objetivo de las imágenes que se reducen
    trigger: int = 0    # solo se reducen si superan estos ppp (evita remuestrear por muy poco)
    q_min: int = 0      # rango de calidad JPEG que puede elegir el buscador
    q_max: int = 0
    psnr: float = 0.0   # fidelidad mínima (dB) por imagen
    flat_jpeg: bool = False   # ¿se permite JPEG también en capturas y dibujos? Solo los niveles más agresivos
    verify_db: float = 0.0    # fidelidad mínima (dB) de las PÁGINAS al verificar el resultado; 0 = la general del motor

    def public(self) -> dict:
        return {"key": self.key, "label": self.label, "desc": self.desc, "lossy": self.lossy, "dpi": self.dpi}


LEVELS: dict[str, Level] = {
    lv.key: lv
    for lv in (
        Level(
            "lossless", "Sin pérdida",
            "Las imágenes quedan intactas: reorganiza el archivo, recomprime sin pérdida y reduce las fuentes. "
            "Ahorra poco en fotos y escaneos.",
        ),
        Level(
            "balanced", "Equilibrado",
            "Imágenes a ~200 ppp con calidad adaptativa. Se ve igual al leer y al imprimir.",
            lossy=True, dpi=200, trigger=260, q_min=58, q_max=88, psnr=36.0,
        ),
        Level(
            "strong", "Fuerte",
            "Imágenes a ~150 ppp. Ideal para enviar por correo o WhatsApp; se nota un poco al ampliar mucho.",
            lossy=True, dpi=150, trigger=200, q_min=45, q_max=80, psnr=33.0,
        ),
        Level(
            "extreme", "Máximo",
            "Imágenes a ~110 ppp, también capturas y dibujos. Para cumplir límites de tamaño estrictos; se nota al hacer zoom.",
            lossy=True, dpi=110, trigger=150, q_min=32, q_max=70, psnr=30.0, flat_jpeg=True,
        ),
        Level(
            "ultra", "Ultra",
            "Imágenes a ~72 ppp: el menor peso posible (hasta ~98 % menos en escaneos y fotos pesadas). "
            "El texto sigue siendo texto, pero las imágenes se ven suaves al ampliar.",
            lossy=True, dpi=72, trigger=100, q_min=20, q_max=70, psnr=24.0, flat_jpeg=True, verify_db=24.0,
        ),
    )
}

LADDER: tuple[str, ...] = ("lossless", "balanced", "strong", "extreme", "ultra")  # de menos a más agresivo
DEFAULT_LEVEL = "balanced"

# Cómo se escribe cada nivel en la terminal (-n), en español; el nombre interno en inglés también se acepta.
NAMES_ES: dict[str, str] = {
    "lossless": "sin-perdida", "balanced": "equilibrado", "strong": "fuerte", "extreme": "maximo", "ultra": "ultra",
}
# Nombres aceptados en la línea de comandos (sin tildes ni espacios) y otras formas de escribirlos.
ALIASES: dict[str, str] = {es: key for key, es in NAMES_ES.items()}
ALIASES.update({"sinperdida": "lossless", "sin_perdida": "lossless", "máximo": "extreme"})


def get_level(key: str | Level) -> Level:
    """Devuelve el nivel por su clave interna (balanced) o por su nombre en español (equilibrado)."""
    if isinstance(key, Level):
        return key
    name = str(key).strip().lower()
    try:
        return LEVELS[ALIASES.get(name, name)]
    except KeyError:
        raise ValueError(f"Nivel desconocido: {key!r}. Opciones: {', '.join(NAMES_ES.values())}") from None
