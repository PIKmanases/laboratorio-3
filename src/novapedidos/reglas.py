"""Reglas de negocio puras (`politicas.md`).

Este módulo no importa pandas, Pydantic, LangChain ni FastAPI: solo la biblioteca estándar.
Las funciones reciben números, fechas y dataclasses simples y devuelven resultados, sin
leer archivos ni red, así que sus pruebas corren en milisegundos.

El ensamblado del `Pedido` completo vive en `pedido.py`; la carga de datos, en `datos.py`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

HORA_CORTE = 14  # §7: desde las 14:00 el pedido cuenta como recibido al día siguiente
UNIDADES_POR_DOCENA = 12


# --------------------------------------------------------------------------- datos simples


@dataclass(frozen=True)
class Producto:
    sku: str
    nombre: str
    categoria: str
    unidades_por_empaque: int
    precio: Decimal  # Decimal, no float: el redondeo de dinero debe ser exacto
    disponible: bool
    sustituto_sku: str | None = None
    marca: str = ""  # familia del producto (la usa la salvaguarda de ambigüedad)
    presentacion: str = ""  # solo informativo (el catálogo del prompt); las reglas no lo usan
    unidad_venta: str = ""  # fardo | caja | display | quintal (idem)


@dataclass(frozen=True)
class Cliente:
    cliente_id: str
    dias_visita: tuple[int, ...]  # 0=lunes ... 6=domingo (como date.weekday())
    limite_credito: Decimal
    saldo_pendiente: Decimal


@dataclass(frozen=True)
class Escala:
    """Un tramo de descuento: desde `cantidad_minima` unidades de venta, `descuento_pct`."""

    categoria: str
    cantidad_minima: int
    descuento_pct: int


@dataclass(frozen=True)
class LineaHistorial:
    pedido_id: str
    cliente_id: str
    fecha_entrega: date
    sku: str
    cantidad: int
    estado: str  # "entregado" | "cancelado"


@dataclass(frozen=True)
class Datos:
    """Datos maestros ya cargados (ver `datos.cargar_datos`)."""

    productos: Mapping[str, Producto]
    clientes: Mapping[str, Cliente]
    escala: tuple[Escala, ...]
    historial: tuple[LineaHistorial, ...]
    sinonimos: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # sku -> alias
    indice: Any = None  # `resolucion.Indice` precalculado por `cargar_datos` (evita recrearlo)


# --------------------------------------------------------------------------- §7 fecha


def fecha_entrega(dias_visita: Iterable[int], fecha_hora: datetime) -> date:
    """Primera visita de la ruta posterior a la fecha de recepción (sin feriados)."""
    dias = set(dias_visita)
    if not dias:
        raise ValueError("el cliente no tiene días de visita")
    recibido = fecha_hora.date()
    if fecha_hora.hour >= HORA_CORTE:
        recibido += timedelta(days=1)
    dia = recibido + timedelta(days=1)
    while dia.weekday() not in dias:
        dia += timedelta(days=1)
    return dia


# --------------------------------------------------------------------------- §2 cantidades


def a_unidades_venta(unidades_sueltas: int, unidades_por_empaque: int) -> int | None:
    """Convierte unidades sueltas a unidades de venta; `None` si no es exacto (no se redondea)."""
    cociente, resto = divmod(unidades_sueltas, unidades_por_empaque)
    return cociente if resto == 0 and cociente > 0 else None


def consolidar(pedidas: Mapping[str, int], accion: str, sku: str, cantidad: int) -> dict[str, int]:
    """Aplica una operación ya resuelta (y con cantidad en unidades de venta) al pedido actual.

    - "agregar": suma a lo ya pedido.
    - "corregir": reemplaza la cantidad (la corrección explícita gana sobre la suma).
    - "quitar": elimina la línea; si el sku no estaba, no hace nada.
    Devuelve un dict nuevo; conserva el orden de aparición.
    """
    nuevo = dict(pedidas)
    if accion == "agregar":
        nuevo[sku] = nuevo.get(sku, 0) + cantidad
    elif accion == "corregir":
        nuevo[sku] = cantidad
    elif accion == "quitar":
        nuevo.pop(sku, None)
    else:
        raise ValueError(f"acción desconocida: {accion!r}")
    return nuevo


# --------------------------------------------------------------------------- §3 habitual


def ultimo_pedido_entregado(
    cliente_id: str, historial: Iterable[LineaHistorial]
) -> dict[str, int] | None:
    """ "Lo de siempre": líneas (sku -> cantidad) del último pedido `entregado` del cliente.

    - "Último" se decide por `fecha_entrega` (el orden de `pedido_id` NO es cronológico);
      si dos pedidos comparten fecha, gana el de mayor `pedido_id`.
    - Los pedidos `cancelado` se ignoran por completo: si el pedido más reciente fue
      cancelado, se usa el entregado anterior.
    - Las cantidades son las del historial, tal cual. Un sku repetido dentro del pedido se suma.
    - Devuelve `None` si el cliente no tiene ningún pedido entregado (o no existe).
    - No consulta el catálogo: un sku descontinuado se devuelve igual (ver `separar_por_catalogo`).
    """
    propios = [h for h in historial if h.cliente_id == cliente_id and h.estado == "entregado"]
    if not propios:
        return None
    ultimo = max(propios, key=lambda h: (h.fecha_entrega, h.pedido_id))
    lineas: dict[str, int] = {}
    for h in propios:
        if h.pedido_id == ultimo.pedido_id:
            lineas[h.sku] = lineas.get(h.sku, 0) + h.cantidad
    return lineas


def separar_por_catalogo(
    lineas: Mapping[str, int], productos: Mapping[str, Producto]
) -> tuple[dict[str, int], list[str]]:
    """Separa las líneas cuyo sku sigue en el catálogo de las que ya no existen.

    Devuelve `(vigentes, descontinuados)`. Nunca se inventa un reemplazo para un sku que
    ya no existe: el llamador decide qué hacer (en `pedido.py`, pasa a pendientes).
    """
    vigentes = {sku: c for sku, c in lineas.items() if sku in productos}
    descontinuados = [sku for sku in lineas if sku not in productos]
    return vigentes, descontinuados


# --------------------------------------------------------------------------- §4 agotados


def sustituto_disponible(producto: Producto, productos: Mapping[str, Producto]) -> Producto | None:
    """El sustituto del producto si existe y está disponible; si no, `None`."""
    if producto.sustituto_sku is None:
        return None
    sustituto = productos.get(producto.sustituto_sku)
    return sustituto if sustituto is not None and sustituto.disponible else None


# --------------------------------------------------------------------------- §5 precios


def descuento_pct(categoria: str, cantidad: int, escala: Iterable[Escala]) -> int:
    """Mayor porcentaje de la categoría cuyo mínimo se alcanza; 0 si ninguno."""
    return max(
        (
            e.descuento_pct
            for e in escala
            if e.categoria == categoria and cantidad >= e.cantidad_minima
        ),
        default=0,
    )


def subtotal(cantidad: int, precio: Decimal, descuento: int) -> Decimal:
    """cantidad × precio × (1 − descuento/100), a 2 decimales con mitad hacia arriba."""
    bruto = Decimal(cantidad) * precio * (Decimal(100) - descuento) / Decimal(100)
    return bruto.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# --------------------------------------------------------------------------- §6 crédito


def excede_credito(saldo_pendiente: Decimal, total: Decimal, limite: Decimal) -> bool:
    return saldo_pendiente + total > limite
