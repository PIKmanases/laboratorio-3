"""Carga de los datos maestros desde `datos/*.parquet` (única capa que usa pandas)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pandas as pd

from .reglas import Cliente, Datos, Escala, LineaHistorial, Producto
from .resolucion import construir_indice

DIR_DATOS = Path(__file__).resolve().parents[2] / "datos"

_DIAS = {
    "lunes": 0,
    "martes": 1,
    "miércoles": 2,
    "jueves": 3,
    "viernes": 4,
    "sábado": 5,
    "domingo": 6,
}


def _filas(df: pd.DataFrame) -> list[dict]:
    # `None` en lugar de NaN para los opcionales.
    return df.astype(object).where(df.notna(), None).to_dict("records")


def cargar_datos(directorio: Path = DIR_DATOS) -> Datos:
    def leer(nombre: str) -> list[dict]:
        return _filas(pd.read_parquet(directorio / f"{nombre}.parquet"))

    productos = {
        f["sku"]: Producto(
            sku=f["sku"],
            nombre=f["nombre"],
            categoria=f["categoria"],
            unidades_por_empaque=int(f["unidades_por_empaque"]),
            precio=Decimal(str(f["precio"])),
            disponible=bool(f["disponible"]),
            sustituto_sku=f["sustituto_sku"],
            marca=f["marca"],
            presentacion=f["presentacion"],
            unidad_venta=f["unidad_venta"],
        )
        for f in leer("productos")
    }
    clientes = {
        f["cliente_id"]: Cliente(
            cliente_id=f["cliente_id"],
            dias_visita=tuple(_DIAS[d.strip().lower()] for d in f["dias_visita"].split(",")),
            limite_credito=Decimal(str(f["limite_credito"])),
            saldo_pendiente=Decimal(str(f["saldo_pendiente"])),
        )
        for f in leer("clientes")
    }
    escala = tuple(
        Escala(f["categoria"], int(f["cantidad_minima"]), int(f["descuento_pct"]))
        for f in leer("precios_escala")
    )
    historial = tuple(
        LineaHistorial(
            pedido_id=f["pedido_id"],
            cliente_id=f["cliente_id"],
            fecha_entrega=pd.Timestamp(f["fecha_entrega"]).date(),
            sku=f["sku"],
            cantidad=int(f["cantidad"]),
            estado=f["estado"],
        )
        for f in leer("historial_pedidos")
    )
    alias: dict[str, list[str]] = {}
    for f in leer("sinonimos"):
        alias.setdefault(f["sku"], []).append(f["alias"])
    sinonimos = {sku: tuple(v) for sku, v in alias.items()}
    return Datos(
        productos=productos,
        clientes=clientes,
        escala=escala,
        historial=historial,
        sinonimos=sinonimos,
        indice=construir_indice(productos, sinonimos),
    )
