"""Mensaje de confirmación al cliente (`Pedido.mensaje_cliente`).

Modo híbrido:
  * **Plantilla** (por defecto): determinista, armada con piezas que dependen del pedido ya
    calculado (saludo, líneas, sustituciones, pendientes o crédito, fecha, cierre).
  * **LLM** (opcional, `MENSAJE_LLM=true` en `.env`): reescribe la plantilla con un tono más
    natural. Su salida pasa por `problemas_del_mensaje`; si inventa o cambia un dato, o falla,
    se usa la plantilla. El LLM nunca decide qué se le dice al cliente, solo cómo suena.

Reglas (`politicas.md` §9): breve, en español, cordial; no promete agotados ni pendientes; no
menciona precios distintos a los calculados; si requiere revisión, dice que un asesor lo
confirmará. Las fechas se escriben con diccionarios propios (sin `locale`).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path

from .reglas import Producto
from .schemas import Estado, MotivoPendiente, Pedido, Pendiente

log = logging.getLogger(__name__)

DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
MESES = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)
PLURALES = {"fardo": "fardos", "caja": "cajas", "display": "displays", "quintal": "quintales"}

DIR_PROMPTS = Path(__file__).resolve().parent / "prompts"
PROMPT_MENSAJE_VERSION = "v1"


class MensajeInvalido(ValueError):
    """El mensaje contradice el pedido calculado."""


# --------------------------------------------------------------------------- piezas


def saludo(fecha_hora: datetime) -> str:
    """Según la hora de recepción: antes de las 12:00 días, hasta las 18:59 tardes, luego noches."""
    h = fecha_hora.hour
    if 5 <= h < 12:
        return "Buenos días"
    if 12 <= h < 19:
        return "Buenas tardes"
    return "Buenas noches"


def fecha_en_espanol(d: date) -> str:
    """'sábado 5 de diciembre' (sin `locale`, con diccionarios)."""
    return f"{DIAS[d.weekday()]} {d.day} de {MESES[d.month - 1]}"


def cantidad_con_unidad(cantidad: int, unidad: str) -> str:
    """'1 fardo', '3 fardos', '2 quintales'. Sin unidad conocida: '3 unidades de venta'."""
    if not unidad:
        return f"{cantidad} unidad de venta" if cantidad == 1 else f"{cantidad} unidades de venta"
    if cantidad == 1:
        return f"1 {unidad}"
    return f"{cantidad} {PLURALES.get(unidad, unidad + 's')}"


def monto(valor: float) -> str:
    return f"Q{valor:,.2f}"


def _nombre(productos: Mapping[str, Producto], sku: str) -> str:
    p = productos.get(sku)
    return p.nombre if p else sku


def _citar(texto: str) -> str:
    """Cita lo que dijo el cliente solo si es corto y de aspecto inocuo (viene de un LLM)."""
    limpio = " ".join(texto.split())
    if 0 < len(limpio) <= 40 and re.fullmatch(r"[\w .,'-]+", limpio):
        return f"«{limpio}»"
    return "ese producto"


def _linea(linea, productos: Mapping[str, Producto]) -> str:
    p = productos.get(linea.sku)
    unidad = p.unidad_venta if p else ""
    return f"- {cantidad_con_unidad(linea.cantidad, unidad)} de {_nombre(productos, linea.sku)}"


def _aviso(pen: Pendiente, productos: Mapping[str, Producto]) -> str:
    m = pen.motivo
    if m is MotivoPendiente.PRODUCTO_AMBIGUO:
        # Solo se ofrecen opciones disponibles: no se promete lo que está agotado.
        opciones = [
            _nombre(productos, s)
            for s in pen.opciones
            if s in productos and productos[s].disponible
        ]
        if len(opciones) > 1:
            extra = f" ¿Cuál de estos: {', '.join(opciones)}?"
        elif opciones:
            extra = f" ¿Se refiere a {opciones[0]}?"
        else:
            extra = ""
        return f"No supimos a cuál producto se refiere con {_citar(pen.texto)}.{extra}"
    if m is MotivoPendiente.PRODUCTO_NO_EXISTE:
        return f"Por ahora no manejamos {_citar(pen.texto)}."
    if m is MotivoPendiente.AGOTADO_SIN_SUSTITUTO:
        nombre = _nombre(productos, pen.opciones[0]) if pen.opciones else _citar(pen.texto)
        return f"{nombre} está agotado por el momento y no lo incluimos."
    if m is MotivoPendiente.CANTIDAD_NO_CONVERTIBLE:
        return (
            f"No pudimos confirmar la cantidad de {_citar(pen.texto)}: "
            "se vende solo por unidad completa."
        )
    if m is MotivoPendiente.SIN_HISTORIAL:
        return "No encontramos un pedido anterior suyo para repetir."
    return "No pudimos interpretar bien su mensaje."  # extraccion_fallida


# --------------------------------------------------------------------------- plantilla


def plantilla(pedido: Pedido, productos: Mapping[str, Producto], fecha_hora: datetime) -> str:
    """Arma el mensaje con piezas que dependen del pedido ya calculado."""
    hola = saludo(fecha_hora)

    if pedido.estado is Estado.FUERA_DE_ALCANCE:
        return (
            f"{hola}. Gracias por escribirnos. Si desea hacer un pedido, envíenos los productos "
            "y las cantidades que necesita. Para cualquier otra consulta, un asesor le atenderá."
        )

    partes: list[str] = []
    # a) saludo
    partes.append(
        f"{hola}. Recibimos su pedido:" if pedido.lineas else f"{hola}. Recibimos su mensaje."
    )
    # b) líneas: nombre del catálogo + unidad de venta
    partes.extend(_linea(ln, productos) for ln in pedido.lineas)
    # c) sustituciones
    for s in pedido.sustituciones:
        partes.append(
            f"Como {_nombre(productos, s.sku_solicitado)} está agotado, le enviaremos "
            f"{_nombre(productos, s.sku_entregado)} en su lugar."
        )
    # d) pendientes o crédito
    revision = pedido.estado is Estado.REQUIERE_REVISION
    avisos = [_aviso(p, productos) for p in pedido.pendientes]
    if "credito_excedido" in {m.value for m in pedido.motivos_revision}:
        avisos.append("Su pedido necesita una revisión adicional de su cuenta.")
    partes.extend(avisos)
    if revision:
        partes.append("Un asesor revisará su pedido y se lo confirmará.")
    # e) fecha
    if pedido.fecha_entrega is not None:
        cuando = fecha_en_espanol(pedido.fecha_entrega)
        if revision:
            partes.append(
                f"La fecha estimada de entrega es el {cuando}, sujeta a esa confirmación."
            )
        else:
            partes.append(f"Total: {monto(pedido.total)}")
            partes.append(f"Se lo entregamos el {cuando}.")
    # f) cierre
    partes.append("Gracias por su paciencia." if revision else "¡Gracias por su pedido!")
    return "\n".join(partes)


# --------------------------------------------------------------------------- validador

_MONTO = re.compile(r"Q\s?(\d[\d,]*(?:\.\d+)?)")
_PORCENTAJE = re.compile(r"(\d+(?:\.\d+)?)\s?%")


def problemas_del_mensaje(
    mensaje: str, pedido: Pedido, productos: Mapping[str, Producto]
) -> list[str]:
    """Contradicciones entre el mensaje y el pedido ya calculado (lista vacía = coherente)."""
    problemas: list[str] = []
    bajo = mensaje.lower()
    # Lo que el cliente escribió, citado entre «», no cuenta como monto ni porcentaje del pedido.
    sin_citas = re.sub(r"«[^»]*»", "", mensaje)

    if pedido.estado is Estado.FUERA_DE_ALCANCE:
        if _MONTO.search(sin_citas) or "%" in sin_citas:
            problemas.append("un mensaje fuera de alcance no debe mencionar montos")
        return problemas

    # cada línea: nombre del producto y su cantidad en la misma línea del mensaje
    for ln in pedido.lineas:
        nombre = _nombre(productos, ln.sku).lower()
        en_linea = [x for x in mensaje.lower().splitlines() if nombre in x]
        if not en_linea:
            problemas.append(f"falta el producto {nombre!r}")
        elif not any(
            re.search(rf"(?<![\d.,]){ln.cantidad}(?![\d.,])", x.replace(nombre, ""))
            for x in en_linea
        ):
            problemas.append(f"la cantidad de {nombre!r} no es {ln.cantidad}")

    # fecha en español
    if pedido.fecha_entrega is not None and fecha_en_espanol(pedido.fecha_entrega) not in bajo:
        problemas.append(f"falta o es distinta la fecha ({fecha_en_espanol(pedido.fecha_entrega)})")

    # montos y porcentajes: solo los que el pedido calculó
    permitidos = {pedido.total, *(ln.subtotal for ln in pedido.lineas)}
    permitidos |= {ln.precio_unitario for ln in pedido.lineas}
    for texto in _MONTO.findall(sin_citas):
        if not any(abs(float(texto.replace(",", "")) - v) < 0.005 for v in permitidos):
            problemas.append(f"monto Q{texto} no corresponde al pedido")
    if (
        pedido.estado is Estado.CONFIRMADO
        and pedido.total
        and f"{pedido.total:,.2f}" not in mensaje
    ):
        problemas.append(f"falta el total Q{pedido.total:,.2f}")
    descuentos = {float(ln.descuento_pct) for ln in pedido.lineas}
    for texto in _PORCENTAJE.findall(sin_citas):
        if float(texto) not in descuentos:
            problemas.append(f"porcentaje {texto}% no corresponde al pedido")

    # revisión humana
    if pedido.estado is Estado.REQUIERE_REVISION and "asesor" not in bajo:
        problemas.append("un pedido en revisión debe decir que un asesor lo confirmará")

    # productos que el pedido no menciona (no se puede prometer algo ajeno)
    mencionables = {ln.sku for ln in pedido.lineas}
    mencionables |= {s.sku_solicitado for s in pedido.sustituciones}
    mencionables |= {s.sku_entregado for s in pedido.sustituciones}
    for pen in pedido.pendientes:
        mencionables |= set(pen.opciones)
    for sku, p in productos.items():
        if sku not in mencionables and p.nombre.lower() in bajo:
            problemas.append(f"menciona {p.nombre!r}, que no está en el pedido")

    # no prometer entregar lo agotado: ninguna línea de producto agotado sin sustituir
    for pen in pedido.pendientes:
        if pen.motivo is MotivoPendiente.AGOTADO_SIN_SUSTITUTO:
            for sku in pen.opciones:
                nombre = _nombre(productos, sku).lower()
                if any(
                    nombre in x and re.search(r"\d", x) and "agotado" not in x
                    for x in bajo.splitlines()
                ):
                    problemas.append(f"parece prometer {nombre!r}, que está agotado")
    return problemas


def validar_mensaje(mensaje: str, pedido: Pedido, productos: Mapping[str, Producto]) -> None:
    problemas = problemas_del_mensaje(mensaje, pedido, productos)
    if problemas:
        raise MensajeInvalido("; ".join(problemas))


# --------------------------------------------------------------------------- redactor híbrido


def _env_activo(valor: str | None) -> bool:
    return (valor or "").strip().lower() in {"1", "true", "si", "sí", "yes", "on"}


class Redactor:
    """Redacta `mensaje_cliente`. Créalo una vez al arrancar la app.

    `MENSAJE_LLM=true` activa el LLM; si está apagado, falla o inventa algo, se usa la plantilla.
    """

    def __init__(self, productos: Mapping[str, Producto], cadena=None):
        self.productos = productos
        self.cadena = cadena  # prompt | llm | parser, o None -> solo plantilla

    @classmethod
    def desde_entorno(cls, productos: Mapping[str, Producto], llm=None) -> Redactor:
        from dotenv import load_dotenv

        load_dotenv()
        if not _env_activo(os.environ.get("MENSAJE_LLM")):
            return cls(productos)
        from langchain_core.output_parsers import StrOutputParser
        from langchain_core.prompts import ChatPromptTemplate

        from .extractor import crear_llm

        llm = llm or crear_llm(os.environ.get("LLM_MODEL_MENSAJE") or None)
        sistema = (DIR_PROMPTS / f"mensaje_{PROMPT_MENSAJE_VERSION}.md").read_text(encoding="utf-8")
        from langchain_core.messages import SystemMessage

        prompt = ChatPromptTemplate.from_messages(
            [SystemMessage(content=sistema), ("human", "Mensaje original:\n{base}")]
        )
        return cls(productos, prompt | llm | StrOutputParser())

    def redactar(self, pedido: Pedido, fecha_hora: datetime) -> str:
        base = plantilla(pedido, self.productos, fecha_hora)
        if self.cadena is None or pedido.estado is Estado.FUERA_DE_ALCANCE:
            return base
        try:
            texto = str(self.cadena.invoke({"base": base})).strip()
            validar_mensaje(texto, pedido, self.productos)
            return texto
        except MensajeInvalido as e:
            log.warning("mensaje del LLM descartado (%s); se usa la plantilla", e)
        except Exception as e:  # el LLM nunca debe impedir confirmar el pedido
            log.error("fallo al redactar con el LLM (%s); se usa la plantilla", e)
        return base
