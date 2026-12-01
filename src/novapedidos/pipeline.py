"""Orquestación: `interpretar(solicitud, deps) -> PedidoResponse`.

Este módulo NO tiene reglas de negocio: solo conecta las piezas ya construidas, en este orden.

    1. buscar cliente   (antes del LLM: un cliente desconocido no gasta tokens -> 404)
    2. extraer          LLM: mensajes -> Extraccion (+ tokens)
    3. fuera de alcance (sin pedido: responde de inmediato)
    4. resolver         historial + operaciones -> qué se pidió, qué quedó pendiente
    5. calcular         disponibilidad/sustitutos, descuentos, totales (Decimal), crédito,
                        motivos de revisión, estado y fecha de entrega
    6. generar_mensaje  plantilla (o LLM validado)
    7. construir_respuesta  Decimal -> float solo aquí; Pydantic valida la respuesta

Cada etapa es una función con nombre propio (`extraer`, `resolver`, `calcular`,
`generar_mensaje`) para que más adelante basten un `@mlflow.trace` por función y se vea cuánto
tarda cada una. Además de la respuesta, `interpretar_con_metadatos` devuelve `Metadatos`
(tokens, latencias, versión del prompt, modelo): son para MLflow, nunca se envían al cliente.

Casos borde (ver también `DECISIONES.md`):
  * Cliente inexistente: `ClienteNoEncontrado`, sin llamar al LLM.
  * El LLM falla tras los reintentos: pedido en `requiere_revision` con el texto original
    (`extraccion_fallida`); nunca se pierde el mensaje ni se inventa un pedido.
  * `es_pedido=false` pero con operaciones o `usa_historial`: se trata como pedido.
  * Pedido sin líneas ni pendientes (p. ej. quitó todo): `fuera_de_alcance`.
  * Quitar un producto que no existe / no estaba pedido: no hace nada. Corregir uno que no se
    pudo resolver, o quitar uno ambiguo: genera pendiente (una persona decide).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

from .extractor import ErrorExtraccion, Extractor, UsoLLM
from .mensaje import Redactor
from .pedido import (
    Calculo,
    ClienteNoEncontrado,
    PedidoResuelto,
    a_pedido,
    buscar_cliente,
    calcular_pedido,
    pedido_por_falla_de_extraccion,
    resolver_operaciones,
)
from .reglas import Cliente, Datos
from .schemas import Estado, Extraccion, Pedido, PedidoResponse, Solicitud

log = logging.getLogger(__name__)

__all__ = [
    "ClienteNoEncontrado",
    "Dependencias",
    "Metadatos",
    "Resultado",
    "calcular",
    "construir_respuesta",
    "extraer",
    "generar_mensaje",
    "interpretar",
    "interpretar_con_metadatos",
    "resolver",
]


@dataclass(frozen=True)
class Dependencias:
    """Lo que el pipeline necesita; se crea una vez al arrancar y se inyecta."""

    datos: Datos
    extractor: Extractor
    redactor: Redactor


@dataclass
class Metadatos:
    """Datos internos de una ejecución (para MLflow y logs). No forman parte de la respuesta."""

    version_prompt: str
    modelo: str | None
    tokens_entrada: int = 0
    tokens_salida: int = 0
    intentos_llm: int = 0
    extraccion_fallida: bool = False
    latencia_total_s: float = 0.0
    latencias_s: dict[str, float] = field(default_factory=dict)  # por etapa

    @property
    def tokens_total(self) -> int:
        return self.tokens_entrada + self.tokens_salida

    def a_dict(self) -> dict:
        return {
            "version_prompt": self.version_prompt,
            "modelo": self.modelo,
            "tokens_entrada": self.tokens_entrada,
            "tokens_salida": self.tokens_salida,
            "tokens_total": self.tokens_total,
            "intentos_llm": self.intentos_llm,
            "extraccion_fallida": self.extraccion_fallida,
            "latencia_total_s": self.latencia_total_s,
            **{f"latencia_{k}_s": v for k, v in self.latencias_s.items()},
        }


@dataclass(frozen=True)
class Resultado:
    respuesta: PedidoResponse
    metadatos: Metadatos


# --------------------------------------------------------------------------- etapas


def extraer(mensajes: list[str], extractor: Extractor) -> tuple[Extraccion, UsoLLM]:
    """Etapa LLM. Lanza `ErrorExtraccion` (con `.uso`) si no hay extracción válida."""
    return extractor.extraer_con_uso(mensajes)


def resolver(extraccion: Extraccion, cliente_id: str, datos: Datos) -> PedidoResuelto:
    """Historial (como agregar) + operaciones, una por una y en orden -> qué se pidió."""
    return resolver_operaciones(extraccion, cliente_id, datos)


def calcular(
    resuelto: PedidoResuelto, cliente: Cliente, fecha_hora: datetime, datos: Datos
) -> Calculo:
    """Disponibilidad, precios, descuentos, totales, crédito, motivos, estado y fecha (Decimal)."""
    return calcular_pedido(resuelto, cliente, fecha_hora, datos)


def generar_mensaje(pedido: Pedido, redactor: Redactor, fecha_hora: datetime) -> str:
    """Mensaje al cliente: plantilla, o LLM validado contra el pedido."""
    return redactor.redactar(pedido, fecha_hora)


def construir_respuesta(pedido: Pedido, mensaje: str) -> PedidoResponse:
    """Revalida el pedido con su mensaje: si algo quedó mal, falla aquí y no en el cliente."""
    return PedidoResponse.model_validate({**pedido.model_dump(), "mensaje_cliente": mensaje})


# --------------------------------------------------------------------------- orquestación


@contextmanager
def _cronometrar(latencias: dict[str, float], etapa: str) -> Iterator[None]:
    t0 = time.perf_counter()
    try:
        yield
    finally:
        latencias[etapa] = time.perf_counter() - t0


def interpretar_con_metadatos(solicitud: Solicitud, deps: Dependencias) -> Resultado:
    """Solicitud -> respuesta validada + metadatos internos."""
    inicio = time.perf_counter()
    meta = Metadatos(version_prompt=deps.extractor.version_prompt, modelo=deps.extractor.modelo)
    lat = meta.latencias_s

    # 1. Cliente primero: si no existe, ClienteNoEncontrado sin gastar tokens.
    cliente = buscar_cliente(solicitud.cliente_id, deps.datos)

    # 2. Extraer. Si el LLM falla tras los reintentos, pedido de respaldo en revisión humana.
    try:
        with _cronometrar(lat, "extraer"):
            extraccion, uso = extraer(solicitud.mensajes, deps.extractor)
    except ErrorExtraccion as e:
        log.error("extracción fallida para %s: %s", solicitud.cliente_id, e)
        uso, meta.extraccion_fallida = e.uso, True
        pedido = pedido_por_falla_de_extraccion(
            solicitud.cliente_id, solicitud.fecha_hora, solicitud.mensajes, deps.datos
        )
    else:
        if not extraccion.es_pedido_efectivo:  # 3. fuera de alcance: de inmediato
            pedido = Pedido(estado=Estado.FUERA_DE_ALCANCE)
        else:  # 4-5. resolver y calcular (a_pedido: único paso Decimal -> float)
            with _cronometrar(lat, "resolver"):
                resuelto = resolver(extraccion, solicitud.cliente_id, deps.datos)
            with _cronometrar(lat, "calcular"):
                pedido = a_pedido(calcular(resuelto, cliente, solicitud.fecha_hora, deps.datos))
    meta.tokens_entrada, meta.tokens_salida = uso.tokens_entrada, uso.tokens_salida
    meta.intentos_llm = uso.intentos

    # 6-7. Mensaje y respuesta validada.
    with _cronometrar(lat, "generar_mensaje"):
        mensaje = generar_mensaje(pedido, deps.redactor, solicitud.fecha_hora)
    respuesta = construir_respuesta(pedido, mensaje)

    meta.latencia_total_s = time.perf_counter() - inicio
    return Resultado(respuesta, meta)


def interpretar(solicitud: Solicitud, deps: Dependencias) -> PedidoResponse:
    """Punto de entrada: solo la respuesta (lo que se envía al cliente)."""
    return interpretar_con_metadatos(solicitud, deps).respuesta
