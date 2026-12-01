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
    Linea,
    MotivoPendiente,
    MotivoRevision,
    Operacion,
    Pedido,
    Pendiente,
    Sustitucion,
    UnidadPedida,
)


class ClienteDesconocido(KeyError):
    """El `cliente_id` no existe en `clientes.parquet`."""


def _candidatos(op: Operacion, productos: dict[str, Producto]) -> list[str]:
    """SKUs que propuso el LLM y que SÍ existen en el catálogo (sin repetir).

    Lo que el modelo diga nunca se acepta sin verificar: un sku inventado se descarta.
    """
    return [c for c in dict.fromkeys(op.candidatos) if c in productos]


def _resolver_sku(
    op: Operacion, productos: dict[str, Producto]
) -> tuple[str | None, Pendiente | None]:
    """Devuelve el sku único o un pendiente. Nunca inventa un sku."""
    validos = _candidatos(op, productos)
    if len(validos) == 1:
        return validos[0], None
    if len(validos) > 1:
        return None, Pendiente(
            motivo=MotivoPendiente.PRODUCTO_AMBIGUO, texto=op.producto, opciones=validos
        )
    return None, Pendiente(motivo=MotivoPendiente.PRODUCTO_NO_EXISTE, texto=op.producto)


def _unidades_de_venta(producto: Producto, op: Operacion) -> int | None:
    """Cantidad del item en unidades de venta (§2). Sin cantidad = 1; `None` si no es exacta."""
    if op.cantidad is None:
        return 1
    if op.unidad is UnidadPedida.VENTA:
        return op.cantidad
    sueltas = op.cantidad * (reglas.UNIDADES_POR_DOCENA if op.unidad is UnidadPedida.DOCENAS else 1)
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
    if extraccion.usa_historial:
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
    for op in extraccion.operaciones:
        if op.accion is Accion.QUITAR:
            # Quitar solo actúa sobre lo que ya está pedido: si el producto no estaba
            # (ni en lo habitual ni en el mensaje), no hace nada y no genera pendientes.
            presentes = [c for c in _candidatos(op, productos) if c in pedidas]
            if len(presentes) == 1:
                del pedidas[presentes[0]]
            elif len(presentes) > 1:  # ambiguo y varios presentes: no se adivina cuál quitar
                pendientes.append(
                    Pendiente(
                        motivo=MotivoPendiente.PRODUCTO_AMBIGUO,
                        texto=op.producto,
                        opciones=presentes,
                    )
                )
            continue
        sku, pendiente = _resolver_sku(op, productos)
        if pendiente is not None:
            pendientes.append(pendiente)
            continue
        cantidad = _unidades_de_venta(productos[sku], op)
        if cantidad is None:
            pendientes.append(
                Pendiente(
                    motivo=MotivoPendiente.CANTIDAD_NO_CONVERTIBLE,
                    texto=op.producto,
                    opciones=[sku],
                )
            )
        elif op.accion is Accion.CORREGIR:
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


def pedido_por_falla_de_extraccion(
    cliente_id: str, fecha_hora: datetime, mensajes: list[str], datos: Datos
) -> Pedido:
    """Pedido de respaldo cuando el LLM no produjo una extracción válida.

    Nunca se descarta en silencio un mensaje que quizá era un pedido: queda en revisión
    humana con el texto original, sin líneas ni total.
    """
    cliente = datos.clientes.get(cliente_id)
    if cliente is None:
        raise ClienteDesconocido(cliente_id)
    texto = " | ".join(mensajes)[:200]
    return Pedido(
        estado=Estado.REQUIERE_REVISION,
        fecha_entrega=reglas.fecha_entrega(cliente.dias_visita, fecha_hora),
        pendientes=[Pendiente(motivo=MotivoPendiente.EXTRACCION_FALLIDA, texto=texto)],
        motivos_revision=[MotivoRevision.EXTRACCION_FALLIDA],
    )
