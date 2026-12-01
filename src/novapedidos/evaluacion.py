"""Comparación de una extracción contra la extracción dorada (sin LLM)."""

from __future__ import annotations

from .schemas import Extraccion, Operacion


def _firma(op: Operacion) -> tuple:
    return (op.accion.value, tuple(sorted(op.candidatos)), op.cantidad, op.unidad.value)


def diferencias(obtenida: Extraccion, esperada: Extraccion) -> list[str]:
    """Lista de diferencias legibles; vacía si coinciden.

    Se comparan es_pedido, usa_historial y, en orden, (accion, candidatos, cantidad, unidad)
    de cada operación. `texto` y `producto` no se comparan: son redacción libre.
    """
    difs: list[str] = []
    for campo in ("es_pedido", "usa_historial"):
        a, e = getattr(obtenida, campo), getattr(esperada, campo)
        if a != e:
            difs.append(f"{campo}: obtuvo {a}, esperaba {e}")
    a_ops, e_ops = obtenida.operaciones, esperada.operaciones
    if len(a_ops) != len(e_ops):
        difs.append(f"operaciones: obtuvo {len(a_ops)}, esperaba {len(e_ops)}")
    for i, (a, e) in enumerate(zip(a_ops, e_ops, strict=False), 1):
        if _firma(a) != _firma(e):
            difs.append(f"op {i} ({e.texto!r}): obtuvo {_firma(a)}, esperaba {_firma(e)}")
    return difs
