"""Caso de uso completo: solicitud del cliente -> `Pedido` (LLM + reglas).

Conserva la firma anterior; la lógica vive en `pipeline.interpretar`.
"""

from __future__ import annotations

from .extractor import Extractor
from .mensaje import Redactor
from .pipeline import Dependencias, interpretar
from .reglas import Datos
from .schemas import Pedido, Solicitud


def procesar(
    solicitud: Solicitud,
    extractor: Extractor,
    datos: Datos,
    redactor: Redactor | None = None,
) -> Pedido:
    redactor = redactor or Redactor(datos.productos)
    return interpretar(solicitud, Dependencias(datos, extractor, redactor))
