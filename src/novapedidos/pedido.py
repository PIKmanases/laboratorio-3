"""Ensambla el `Pedido` final aplicando `politicas.md` a lo que extrajo el LLM.

Orquesta las funciones puras de `reglas.py`; no hace E/S ni llama a ningún modelo.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from . import reglas
from .reglas import Datos, Producto
from .schemas import (
    Accion,
    Estado,
    Extraccion,
    ItemExtraido,
    Linea,
    MotivoPendiente,
    MotivoRevision,
    Pedido,
    Pendiente,
    Sustitucion,
    UnidadPedida,
)


class ClienteDesconocido(KeyError):
    """El `cliente_id` no existe en `clientes.parquet`."""


def _candidatos(item: ItemExtraido, productos: dict[str, Producto]) -> list[str]:
    """Skus del catálogo a los que podría referirse el item (sin repetir)."""
    posibles = [item.sku] if item.sku is not None else item.candidatos
    return [c for c in dict.fromkeys(posibles) if c in productos]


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


def _unidades_de_venta(producto: Producto, item: ItemExtraido) -> int | None:
    """Cantidad del item en unidades de venta (§2). Sin cantidad = 1; `None` si no es exacta."""
    if item.cantidad is None:
        return 1
    if item.unidad is UnidadPedida.VENTA:
        return item.cantidad
    sueltas = item.cantidad * (
        reglas.UNIDADES_POR_DOCENA if item.unidad is UnidadPedida.DOCENAS else 1
    )
    return reglas.a_unidades_venta(sueltas, producto.unidades_por_empaque)


def construir_pedido(
    cliente_id: str, fecha_hora: datetime, extraccion: Extraccion, datos: Datos
) -> Pedido:
    if not extraccion.es_pedido:
        return Pedido(estado=Estado.FUERA_DE_ALCANCE)

    cliente = datos.clientes.get(cliente_id)
    if cliente is None:
        raise ClienteDesconocido(cliente_id)
    productos = datos.productos

    pendientes: list[Pendiente] = []
    pedidas: dict[str, int] = {}  # sku -> unidades de venta, en orden de aparición

    # §3 lo de siempre: base sobre la que se aplican agregados y exclusiones.
    # - Sin pedido entregado previo -> pendiente `sin_historial`.
    # - Un sku del historial que ya no está en el catálogo NO se ignora en silencio ni se
    #   reemplaza: va a pendientes (`producto_no_existe`) para que una persona lo vea, porque
    #   entregar "lo de siempre" incompleto sin avisar sería un error silencioso.
    if extraccion.usa_habitual:
        habitual = reglas.ultimo_pedido_entregado(cliente_id, datos.historial)
        if habitual is None:
            pendientes.append(
                Pendiente(motivo=MotivoPendiente.SIN_HISTORIAL, texto="lo de siempre")
            )
        else:
            vigentes, descontinuados = reglas.separar_por_catalogo(habitual, productos)
            pedidas.update(vigentes)
            for sku in descontinuados:
                pendientes.append(
                    Pendiente(
                        motivo=MotivoPendiente.PRODUCTO_NO_EXISTE,
                        texto=f"lo de siempre: {sku} (ya no está en el catálogo)",
                    )
                )

    # §1-2 items del mensaje, en orden (las correcciones dependen del orden).
    for item in extraccion.items:
        if item.accion is Accion.QUITAR:
            # Quitar solo actúa sobre lo que ya está pedido: si el producto no estaba
            # (ni en lo habitual ni en el mensaje), no hace nada y no genera pendientes.
            presentes = [c for c in _candidatos(item, productos) if c in pedidas]
            if len(presentes) == 1:
                del pedidas[presentes[0]]
            elif len(presentes) > 1:  # ambiguo y varios presentes: no se adivina cuál quitar
                pendientes.append(
                    Pendiente(
                        motivo=MotivoPendiente.PRODUCTO_AMBIGUO,
                        texto=item.texto,
                        opciones=presentes,
                    )
                )
            continue
        sku, pendiente = _resolver_sku(item, productos)
        if pendiente is not None:
            pendientes.append(pendiente)
            continue
        cantidad = _unidades_de_venta(productos[sku], item)
        if cantidad is None:
            pendientes.append(
                Pendiente(
                    motivo=MotivoPendiente.CANTIDAD_NO_CONVERTIBLE,
                    texto=item.texto,
                    opciones=[sku],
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
            sustituto = reglas.sustituto_disponible(producto, productos)
            if sustituto is None:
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
        desc = reglas.descuento_pct(p.categoria, cantidad, datos.escala)
        sub = reglas.subtotal(cantidad, p.precio, desc)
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
    if reglas.excede_credito(cliente.saldo_pendiente, total, cliente.limite_credito):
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
        fecha_entrega=reglas.fecha_entrega(cliente.dias_visita, fecha_hora),
        sustituciones=sustituciones,
        pendientes=pendientes,
        motivos_revision=motivos,
    )
