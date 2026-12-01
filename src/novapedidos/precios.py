"""Costo de una solicitud: tokens x precio por token del modelo en OpenRouter.

`consultar_precio` lee `GET {OPENROUTER_BASE_URL}/models` (listado público, sin clave) UNA vez al
arrancar. Si falla o el modelo no declara un precio fijo, devuelve `None` y el costo queda sin
registrar: el costo es un dato de observabilidad y nunca debe impedir atender un pedido.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import httpx

log = logging.getLogger(__name__)

TIMEOUT_PRECIOS_S = 3.0


@dataclass(frozen=True)
class PrecioModelo:
    """USD por token (no por millón), como lo publica OpenRouter."""

    entrada: Decimal
    salida: Decimal


def costo_usd(precio: PrecioModelo, tokens_entrada: int, tokens_salida: int) -> Decimal:
    return tokens_entrada * precio.entrada + tokens_salida * precio.salida


def _precio_de(pricing: dict) -> PrecioModelo | None:
    try:
        entrada, salida = Decimal(str(pricing["prompt"])), Decimal(str(pricing["completion"]))
    except (KeyError, InvalidOperation, TypeError):
        return None
    # OpenRouter usa "-1" para modelos de precio variable (p. ej. el enrutador automático).
    return None if entrada < 0 or salida < 0 else PrecioModelo(entrada, salida)


def consultar_precio(
    modelo: str | None, base_url: str, timeout: float = TIMEOUT_PRECIOS_S
) -> PrecioModelo | None:
    """Precio por token de `modelo` en OpenRouter, o `None` si no se pudo saber."""
    if not modelo:
        return None
    try:
        r = httpx.get(f"{base_url.rstrip('/')}/models", timeout=timeout)
        r.raise_for_status()
        for m in r.json()["data"]:
            if m.get("id") == modelo:
                return _precio_de(m.get("pricing") or {})
    except Exception as e:  # red, JSON, formato: nada de esto debe tumbar el arranque
        log.warning("no se pudo consultar el precio de %s: %s", modelo, type(e).__name__)
        return None
    log.warning("el modelo %s no aparece en el listado de precios", modelo)
    return None
