"""Carga de los datos maestros desde `datos/*.parquet`."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .schemas import Cliente, EscalaDescuento, LineaHistorial, Producto

DIR_DATOS = Path(__file__).resolve().parents[2] / "datos"


@dataclass(frozen=True)
class Datos:
    productos: dict[str, Producto]
    clientes: dict[str, Cliente]
    escala: list[EscalaDescuento]
    historial: list[LineaHistorial]
    sinonimos: dict[str, list[str]]  # sku -> alias conocidos (no exhaustivo)


def _filas(df: pd.DataFrame) -> list[dict]:
    # `None` en lugar de NaN para que Pydantic acepte los opcionales.
    return df.astype(object).where(df.notna(), None).to_dict("records")


def cargar_datos(directorio: Path = DIR_DATOS) -> Datos:
    leer = lambda nombre: pd.read_parquet(directorio / f"{nombre}.parquet")  # noqa: E731

    productos = [Producto(**f) for f in _filas(leer("productos"))]
    clientes = []
    for f in _filas(leer("clientes")):
        f["dias_visita"] = [d.strip() for d in f["dias_visita"].split(",")]
        clientes.append(Cliente(**f))
    escala = [EscalaDescuento(**f) for f in _filas(leer("precios_escala"))]
    historial = [LineaHistorial(**f) for f in _filas(leer("historial_pedidos"))]

    sinonimos: dict[str, list[str]] = {}
    for f in _filas(leer("sinonimos")):
        sinonimos.setdefault(f["sku"], []).append(f["alias"])

    return Datos(
        productos={p.sku: p for p in productos},
        clientes={c.cliente_id: c for c in clientes},
        escala=escala,
        historial=historial,
        sinonimos=sinonimos,
    )
