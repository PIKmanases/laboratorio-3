"""Ensambla el `Pedido` final aplicando `politicas.md` a lo que extrajo el LLM.

Orquesta las funciones puras de `reglas.py`; no hace E/S ni llama a ningún modelo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from . import reglas, resolucion
from .reglas import Cliente, Datos, Producto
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


class ClienteNoEncontrado(KeyError):
    """El `cliente_id` no existe en `clientes.parquet` (la API lo traduce a 404)."""


def buscar_cliente(cliente_id: str, datos: Datos) -> Cliente:
    cliente = datos.clientes.get(cliente_id)
    if cliente is None:
        raise ClienteNoEncontrado(cliente_id)
    return cliente


@dataclass
class PedidoResuelto:
    """Resultado de `resolver_operaciones`: qué se pidió (sku -> unidades de venta, en orden de
    aparición) y qué quedó sin resolver."""

    pedidas: dict[str, int] = field(default_factory=dict)
    pendientes: list[Pendiente] = field(default_factory=list)


@dataclass(frozen=True)
class LineaCalculada:
    sku: str
    cantidad: int
    precio_unitario: Decimal
    descuento_pct: int
    subtotal: Decimal


@dataclass
class Calculo:
    """Pedido calculado con `Decimal`; se convierte a `float` solo en `a_pedido`."""

    estado: Estado
    lineas: list[LineaCalculada] = field(default_factory=list)
    total: Decimal = Decimal(0)
    fecha_entrega: date | None = None
    sustituciones: list[Sustitucion] = field(default_factory=list)
    pendientes: list[Pendiente] = field(default_factory=list)
    motivos_revision: list[MotivoRevision] = field(default_factory=list)


def _resolver(
    op: Operacion, indice: resolucion.Indice, universo: set[str] | None
) -> resolucion.Resolucion:
    """Mención -> Resuelto | Ambiguo | NoExiste (cascada de `resolucion.resolver`).

    Lo que el LLM proponga en `candidatos` solo se usa como último recurso y siempre se valida
    contra el catálogo: un sku inventado se descarta.
    """
    return resolucion.resolver(op.producto, indice, candidatos_llm=op.candidatos, universo=universo)


def _unidades_de_venta(producto: Producto, op: Operacion) -> int | None:
    """Cantidad del item en unidades de venta (§2). Sin cantidad = 1; `None` si no es exacta."""
    if op.cantidad is None:
        return 1
    if op.unidad is UnidadPedida.VENTA:
        return op.cantidad
    sueltas = op.cantidad * (reglas.UNIDADES_POR_DOCENA if op.unidad is UnidadPedida.DOCENAS else 1)
    return reglas.a_unidades_venta(sueltas, producto.unidades_por_empaque)


def resolver_operaciones(extraccion: Extraccion, cliente_id: str, datos: Datos) -> PedidoResuelto:
    """Operaciones -> qué se pidió. Primero lo de siempre (si aplica), luego las operaciones del
    mensaje en orden: por cada una, resolver -> convertir unidades -> consolidar."""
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

    # Operaciones del mensaje, en orden (las correcciones dependen del orden).
    # Por cada una: resolver -> convertir unidades (solo si quedó resuelta) -> consolidar.
    indice = datos.indice or resolucion.construir_indice(productos, datos.sinonimos)
    for op in extraccion.operaciones:
        accion = op.accion.value
        mencion = resolucion.mencion_sin_cantidad(op.producto) or op.producto

        # 1. Resolver. Quitar y corregir se refieren a lo que YA está en el pedido: se busca
        #    primero entre esos skus ("sin desodorante fresco" no puede ser otra cosa).
        sobre_el_pedido = op.accion in (Accion.QUITAR, Accion.CORREGIR)
        resuelto = _resolver(op, indice, set(pedidas) if sobre_el_pedido else None)
        if op.accion is Accion.CORREGIR and isinstance(resuelto, resolucion.NoExiste):
            resuelto = _resolver(op, indice, None)  # corrige algo que no estaba: es un alta
        if isinstance(resuelto, resolucion.Ambiguo):
            pendientes.append(
                Pendiente(
                    motivo=MotivoPendiente.PRODUCTO_AMBIGUO,
                    texto=mencion,
                    opciones=list(resuelto.opciones),  # ordenadas; incluyen agotados
                )
            )
            continue
        if isinstance(resuelto, resolucion.NoExiste):
            if op.accion is not Accion.QUITAR:  # quitar algo que no estaba no hace nada
                pendientes.append(
                    Pendiente(motivo=MotivoPendiente.PRODUCTO_NO_EXISTE, texto=mencion)
                )
            continue
        sku = resuelto.sku

        # 2. Convertir unidades (necesita unidades_por_empaque, por eso va después de resolver).
        if op.accion is Accion.QUITAR:
            cantidad = 0
        else:
            cantidad = _unidades_de_venta(productos[sku], op)
            if cantidad is None:
                pendientes.append(
                    Pendiente(
                        motivo=MotivoPendiente.CANTIDAD_NO_CONVERTIBLE,
                        texto=mencion,
                        opciones=[sku],
                    )
                )
                continue

        # 3. Consolidar: agregar suma, corregir reemplaza, quitar elimina.
        pedidas = reglas.consolidar(pedidas, accion, sku, cantidad)

    return PedidoResuelto(pedidas, pendientes)


def calcular_pedido(
    resuelto: PedidoResuelto, cliente: Cliente, fecha_hora: datetime, datos: Datos
) -> Calculo:
    """Orden fijo del pipeline, después de resolver: disponibilidad y sustitutos -> descuentos ->
    totales -> crédito -> fecha -> estado. Todo en `Decimal`."""
    productos = datos.productos
    pedidas = resuelto.pedidas
    pendientes = list(resuelto.pendientes)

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
    lineas: list[LineaCalculada] = []
    total = Decimal(0)
    for sku, cantidad in finales.items():
        p = productos[sku]
        desc = reglas.descuento_pct(p.categoria, cantidad, datos.escala)
        sub = reglas.subtotal(cantidad, p.precio, desc)
        total += sub
        lineas.append(
            LineaCalculada(
                sku=sku,
                cantidad=cantidad,
                precio_unitario=p.precio,
                descuento_pct=desc,
                subtotal=sub,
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
        return Calculo(estado=Estado.FUERA_DE_ALCANCE)

    return Calculo(
        estado=estado,
        lineas=lineas,
        total=total,
        fecha_entrega=reglas.fecha_entrega(cliente.dias_visita, fecha_hora),
        sustituciones=sustituciones,
        pendientes=pendientes,
        motivos_revision=motivos,
    )


def a_pedido(calculo: Calculo) -> Pedido:
    """Único punto donde `Decimal` pasa a `float`. Pydantic valida las invariantes del pedido."""
    return Pedido(
        estado=calculo.estado,
        lineas=[
            Linea(
                sku=ln.sku,
                cantidad=ln.cantidad,
                precio_unitario=float(ln.precio_unitario),
                descuento_pct=ln.descuento_pct,
                subtotal=float(ln.subtotal),
            )
            for ln in calculo.lineas
        ],
        total=float(calculo.total),
        fecha_entrega=calculo.fecha_entrega,
        sustituciones=calculo.sustituciones,
        pendientes=calculo.pendientes,
        motivos_revision=calculo.motivos_revision,
    )


def construir_pedido(
    cliente_id: str, fecha_hora: datetime, extraccion: Extraccion, datos: Datos
) -> Pedido:
    """Extracción -> `Pedido` (sin mensaje al cliente). Compone las etapas de `pipeline.py`."""
    if not extraccion.es_pedido_efectivo:
        return Pedido(estado=Estado.FUERA_DE_ALCANCE)
    cliente = buscar_cliente(cliente_id, datos)
    resuelto = resolver_operaciones(extraccion, cliente_id, datos)
    return a_pedido(calcular_pedido(resuelto, cliente, fecha_hora, datos))


def pedido_por_falla_de_extraccion(
    cliente_id: str, fecha_hora: datetime, mensajes: list[str], datos: Datos
) -> Pedido:
    """Pedido de respaldo cuando el LLM no produjo una extracción válida.

    Nunca se descarta en silencio un mensaje que quizá era un pedido: queda en revisión
    humana con el texto original, sin líneas ni total.
    """
    cliente = buscar_cliente(cliente_id, datos)
    texto = " | ".join(mensajes)[:200]
    return Pedido(
        estado=Estado.REQUIERE_REVISION,
        fecha_entrega=reglas.fecha_entrega(cliente.dias_visita, fecha_hora),
        pendientes=[Pendiente(motivo=MotivoPendiente.EXTRACCION_FALLIDA, texto=texto)],
        motivos_revision=[MotivoRevision.EXTRACCION_FALLIDA],
    )
