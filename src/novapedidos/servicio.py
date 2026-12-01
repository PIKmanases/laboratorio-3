"""Caso de uso completo: solicitud del cliente -> `Pedido` (LLM + reglas)."""

from __future__ import annotations

import logging

from .extractor import ErrorExtraccion, Extractor
from .mensaje import Redactor
from .pedido import construir_pedido, pedido_por_falla_de_extraccion
from .reglas import Datos
from .schemas import Pedido, Solicitud

log = logging.getLogger(__name__)


def procesar(
    solicitud: Solicitud,
    extractor: Extractor,
    datos: Datos,
    redactor: Redactor | None = None,
) -> Pedido:
    """Interpreta los mensajes con el LLM, calcula el pedido con las reglas y redacta el mensaje.

    Si el LLM falla de forma definitiva, devuelve un pedido en revisión humana (con el texto
    original) en lugar de perder el mensaje o inventar un pedido.
    """
    try:
        extraccion = extractor.extraer(solicitud.mensajes)
    except ErrorExtraccion as e:
        log.error("extracción fallida para %s: %s", solicitud.cliente_id, e)
        pedido = pedido_por_falla_de_extraccion(
            solicitud.cliente_id, solicitud.fecha_hora, solicitud.mensajes, datos
        )
    else:
        pedido = construir_pedido(solicitud.cliente_id, solicitud.fecha_hora, extraccion, datos)
    redactor = redactor or Redactor(datos.productos)
    return pedido.model_copy(
        update={"mensaje_cliente": redactor.redactar(pedido, solicitud.fecha_hora)}
    )
