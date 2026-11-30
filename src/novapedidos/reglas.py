"""Reglas de negocio deterministas (`politicas.md`).

El LLM solo produce una `Extraccion`; todo lo que sigue (conversión de unidades, "lo de
siempre", agotados y sustitutos, precios, descuentos, crédito, fecha de entrega y estado)
se calcula aquí, sin LLM, para que sea verificable y reproducible.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from .datos import Datos
from .schemas import (
    Accion,
    EscalaDescuento,
    Estado,
    Extraccion,
    ItemExtraido,
    Linea,
    LineaHistorial,
    MotivoPendiente,
    MotivoRevision,
    Pedido,
    Pendiente,
    Producto,
    Sustitucion,
    UnidadPedida,
)

HORA_CORTE = 14  # §7: desde las 14:00 el pedido cuenta como recibido al día siguiente
UNIDADES_POR_DOCENA = 12

_DIAS = {
    "lunes": 0,
    "martes": 1,
    "miércoles": 2,
    "jueves": 3,
    "viernes": 4,
    "sábado": 5,
    "domingo": 6,
}


class ClienteDesconocido(KeyError):
    """El `cliente_id` no existe en `clientes.parquet`."""


# --------------------------------------------------------------------------- §7 fecha


def fecha_entrega(dias_visita: list[str], fecha_hora: datetime) -> date:
    """Primera visita de la ruta posterior a la fecha de recepción (sin feriados)."""
    recibido = fecha_hora.date()
    if fecha_hora.hour >= HORA_CORTE:
        recibido += timedelta(days=1)
    dias = {_DIAS[d.strip().lower()] for d in dias_visita}
    dia = recibido + timedelta(days=1)
    while dia.weekday() not in dias:
        dia += timedelta(days=1)
    return dia


# --------------------------------------------------------------------------- §2 cantidades


def a_unidades_venta(producto: Producto, cantidad: int | None, unidad: UnidadPedida) -> int | None:
    """Convierte lo pedido a unidades de venta; `None` si la conversión no es exacta.

    Sin cantidad se asume 1 unidad de venta. Nunca se redondea.
    """
    if cantidad is None:
        return 1
    if unidad is UnidadPedida.VENTA:
        return cantidad
    sueltas = cantidad * (UNIDADES_POR_DOCENA if unidad is UnidadPedida.DOCENAS else 1)
    cociente, resto = divmod(sueltas, producto.unidades_por_empaque)
    return cociente if resto == 0 and cociente > 0 else None


# --------------------------------------------------------------------------- §3 habitual


def ultimo_pedido_entregado(
    cliente_id: str, historial: list[LineaHistorial]
) -> dict[str, int] | None:
    """Líneas del último pedido `entregado` del cliente (los cancelados no cuentan)."""
    propios = [h for h in historial if h.cliente_id == cliente_id and h.estado == "entregado"]
    if not propios:
        return None
    ultimo = max(propios, key=lambda h: (h.fecha_entrega, h.pedido_id))
    lineas: dict[str, int] = {}
    for h in propios:
        if h.pedido_id == ultimo.pedido_id:
            lineas[h.sku] = lineas.get(h.sku, 0) + h.cantidad
    return lineas


# --------------------------------------------------------------------------- §5 precios


def descuento_pct(categoria: str, cantidad: int, escala: list[EscalaDescuento]) -> int:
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


# --------------------------------------------------------------------------- pedido completo


def _resolver_sku(
    item: ItemExtraido, productos: dict[str, Producto]
) -> tuple[str | None, Pendiente | None]:
    """Devuelve el sku único o un pendiente. Nunca inventa un sku."""
    if item.sku is not None:
        if item.sku in productos:
            return item.sku, None
        return None, Pendiente(motivo=MotivoPendiente.PRODUCTO_NO_EXISTE, texto=item.texto)
    validos = [c for c in dict.fromkeys(item.candidatos) if c in productos]
    if len(validos) == 1:
        return validos[0], None
    if len(validos) > 1:
        return None, Pendiente(
            motivo=MotivoPendiente.PRODUCTO_AMBIGUO, texto=item.texto, opciones=validos
        )
    return None, Pendiente(motivo=MotivoPendiente.PRODUCTO_NO_EXISTE, texto=item.texto)


def construir_pedido(
    cliente_id: str, fecha_hora: datetime, extraccion: Extraccion, datos: Datos
) -> Pedido:
    """Aplica `politicas.md` a lo que entendió el LLM y devuelve el `Pedido` final."""
    if not extraccion.es_pedido:
        return Pedido(estado=Estado.FUERA_DE_ALCANCE)

    cliente = datos.clientes.get(cliente_id)
    if cliente is None:
        raise ClienteDesconocido(cliente_id)
    productos = datos.productos

    pendientes: list[Pendiente] = []
    pedidas: dict[str, int] = {}  # sku -> unidades de venta, en orden de aparición

    # §3 lo de siempre: base sobre la que se aplican agregados y exclusiones.
    if extraccion.usa_habitual:
        habitual = ultimo_pedido_entregado(cliente_id, datos.historial)
        if habitual is None:
            pendientes.append(
                Pendiente(motivo=MotivoPendiente.SIN_HISTORIAL, texto="lo de siempre")
            )
        else:
            pedidas.update(habitual)

    # §1-2 items del mensaje, en orden (las correcciones dependen del orden).
    for item in extraccion.items:
        sku, pendiente = _resolver_sku(item, productos)
        if pendiente is not None:
            pendientes.append(pendiente)
            continue
        if item.accion is Accion.QUITAR:
            pedidas.pop(sku, None)
            continue
        cantidad = a_unidades_venta(productos[sku], item.cantidad, item.unidad)
        if cantidad is None:
            pendientes.append(
                Pendiente(
                    motivo=MotivoPendiente.CANTIDAD_NO_CONVERTIBLE, texto=item.texto, opciones=[sku]
                )
            )
        elif item.accion is Accion.CORREGIR:
            pedidas[sku] = cantidad
        else:
            pedidas[sku] = pedidas.get(sku, 0) + cantidad

    # §4 agotados: sustituto disponible o pendiente.
    finales: dict[str, int] = {}
    sustituciones: list[Sustitucion] = []
    for sku, cantidad in pedidas.items():
        producto = productos[sku]
        entrega = producto
        if not producto.disponible:
            sustituto = productos.get(producto.sustituto_sku) if producto.sustituto_sku else None
            if sustituto is None or not sustituto.disponible:
                pendientes.append(
                    Pendiente(
                        motivo=MotivoPendiente.AGOTADO_SIN_SUSTITUTO,
                        texto=producto.nombre,
                        opciones=[sku],
                    )
                )
                continue
            entrega = sustituto
            sustituciones.append(
                Sustitucion(sku_solicitado=sku, sku_entregado=sustituto.sku, cantidad=cantidad)
            )
        finales[entrega.sku] = finales.get(entrega.sku, 0) + cantidad

    # §5 precios y descuentos.
    lineas: list[Linea] = []
    total = Decimal(0)
    for sku, cantidad in finales.items():
        p = productos[sku]
        desc = descuento_pct(p.categoria, cantidad, datos.escala)
        sub = subtotal(cantidad, p.precio, desc)
        total += sub
        lineas.append(
            Linea(
                sku=sku,
                cantidad=cantidad,
                precio_unitario=float(p.precio),
                descuento_pct=desc,
                subtotal=float(sub),
            )
        )

    # §6 crédito + §8 estado.
    motivos: list[MotivoRevision] = list(
        dict.fromkeys(MotivoRevision(p.motivo.value) for p in pendientes)
    )
    if excede_credito(cliente.saldo_pendiente, total, cliente.limite_credito):
        motivos.append(MotivoRevision.CREDITO_EXCEDIDO)

    if motivos:
        estado = Estado.REQUIERE_REVISION
    elif lineas:
        estado = Estado.CONFIRMADO
    else:
        # Dijo ser pedido pero no quedó nada que entregar ni nada que revisar
        # (p. ej. quitó todo): equivale a un mensaje sin pedido.
        return Pedido(estado=Estado.FUERA_DE_ALCANCE)

    return Pedido(
        estado=estado,
        lineas=lineas,
        total=float(total),
        fecha_entrega=fecha_entrega(cliente.dias_visita, fecha_hora),
        sustituciones=sustituciones,
        pendientes=pendientes,
        motivos_revision=motivos,
    )
