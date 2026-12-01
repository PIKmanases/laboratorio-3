"""Extracción con LLM: mensajes del cliente -> `Extraccion` (contrato de `schemas.py`).

Qué hace el LLM aquí: solo interpretar lenguaje informal. No ve al cliente, ni su crédito,
ni precios, ni disponibilidad, ni fechas; el catálogo que recibe lleva solo sku, nombre,
presentación, unidad de venta y alias. Qué hace el código: validar todo lo que el modelo
devuelve (esquema estricto, trazabilidad al texto original, skus existentes) y calcular el
pedido (`pedido.py`).

El prompt está versionado en `prompts/extraccion_<version>.md` (+ `_ejemplos.json`). Al
cambiarlo, crea una versión nueva (v2, ...) en vez de editar la anterior: así cada corrida de
evaluación en MLflow queda atada al prompt exacto que la produjo.

`Extractor` se crea UNA vez al arrancar la app (cliente HTTP, catálogo y prompt incluidos) y
se reutiliza en cada solicitud.

Manejo de errores (`Extractor.extraer`):
  1. Respuesta inválida (no cumple el esquema, JSON roto, incoherente, o una operación cuyo
     `texto` no aparece en los mensajes): se reintenta con el error como retroalimentación,
     hasta `max_intentos`.
  2. Error de transporte (timeout, 429, 5xx): `ChatOpenAI` ya reintenta (`max_retries`); si aun
     así falla, no se reintenta aquí.
  3. Si se agotan los intentos: `ErrorExtraccion`. `servicio.procesar` lo convierte en un
     pedido para revisión humana; un mensaje nunca se descarta en silencio ni se rellena con
     datos supuestos.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import SystemMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable
from pydantic import ValidationError

from .reglas import Datos, Producto
from .resolucion import coincide_palabra, normalizar
from .schemas import Extraccion

log = logging.getLogger(__name__)

PROMPT_VERSION = "v1"
DIR_PROMPTS = Path(__file__).resolve().parent / "prompts"

HUMANO = """\
<mensajes_cliente>
{mensajes}
</mensajes_cliente>
{correccion}"""


@dataclass(frozen=True)
class UsoLLM:
    """Consumo de una extracción (suma de todos los intentos). Es metadato interno."""

    tokens_entrada: int = 0
    tokens_salida: int = 0
    intentos: int = 0


class ErrorExtraccion(Exception):
    """El LLM no produjo una extracción válida (o no se pudo llamar)."""

    def __init__(self, causa: str, intentos: int, uso: UsoLLM | None = None):
        super().__init__(f"extracción fallida tras {intentos} intento(s): {causa}")
        self.causa = causa
        self.intentos = intentos
        self.uso = uso or UsoLLM(intentos=intentos)  # los tokens gastados no se pierden


class ErrorConfiguracion(RuntimeError):
    """Falta configuración (por ejemplo la clave de OpenRouter)."""


class ErrorTrazabilidad(ValueError):
    """Una operación cita un `texto` que no está en los mensajes del cliente."""


# --------------------------------------------------------------------------- prompt


def cargar_plantilla(version: str = PROMPT_VERSION) -> str:
    return (DIR_PROMPTS / f"extraccion_{version}.md").read_text(encoding="utf-8")


def cargar_ejemplos(version: str = PROMPT_VERSION) -> list[dict]:
    ruta = DIR_PROMPTS / f"extraccion_{version}_ejemplos.json"
    return json.loads(ruta.read_text(encoding="utf-8"))


def _celda(texto: str) -> str:
    return texto.replace("|", "/").strip()


def formatear_catalogo(
    productos: Mapping[str, Producto], sinonimos: Mapping[str, tuple[str, ...]] | None = None
) -> str:
    """Tabla compacta: sku | nombre | presentación | unidad de venta | pistas.

    Sin precios, disponibilidad ni sustitutos: el LLM no los necesita ni debe verlos.
    """
    sinonimos = sinonimos or {}
    filas = ["sku | nombre | presentación | unidad de venta | pistas (alias)"]
    for sku, p in productos.items():
        pistas = ", ".join(_celda(a) for a in sinonimos.get(sku, ()))
        filas.append(
            f"{sku} | {_celda(p.nombre)} | {_celda(p.presentacion)} | {_celda(p.unidad_venta)}"
            f" | {pistas}".rstrip(" |")
        )
    return "\n".join(filas)


def formatear_mensajes(mensajes: list[str]) -> str:
    # Se quitan los '<' y '>' para que un mensaje no pueda cerrar la etiqueta de datos.
    limpios = [m.replace("<", "‹").replace(">", "›") for m in mensajes]
    return "\n".join(f"Mensaje {i}: {m}" for i, m in enumerate(limpios, 1))


def formatear_ejemplos(ejemplos: list[dict]) -> str:
    bloques = []
    for i, ej in enumerate(ejemplos, 1):
        salida = Extraccion.model_validate(ej["extraccion"]).model_dump(mode="json")
        bloques.append(
            f"## Ejemplo {i}\n"
            f"<mensajes_cliente>\n{formatear_mensajes(ej['mensajes'])}\n</mensajes_cliente>\n"
            f"Salida:\n{json.dumps(salida, ensure_ascii=False)}"
        )
    return "\n\n".join(bloques)


def construir_sistema(catalogo: str, version: str = PROMPT_VERSION) -> str:
    return (
        cargar_plantilla(version)
        .replace("{{CATALOGO}}", catalogo)
        .replace("{{EJEMPLOS}}", formatear_ejemplos(cargar_ejemplos(version)))
    )


def construir_prompt(
    productos: Mapping[str, Producto],
    sinonimos: Mapping[str, tuple[str, ...]] | None = None,
    version: str = PROMPT_VERSION,
) -> ChatPromptTemplate:
    """Mensaje de sistema fijo (rol, convenciones, seguridad, catálogo, ambigüedad, ejemplos)
    + mensaje humano con los mensajes numerados. Variables: `mensajes` y `correccion`."""
    sistema = construir_sistema(formatear_catalogo(productos, sinonimos), version)
    # SystemMessage literal: sus llaves (JSON de los ejemplos) no se interpretan como variables.
    return ChatPromptTemplate.from_messages([SystemMessage(content=sistema), ("human", HUMANO)])


# --------------------------------------------------------------------------- cadena y cliente


def construir_cadena(
    llm: BaseChatModel, prompt: ChatPromptTemplate, metodo: str = "function_calling"
) -> Runnable:
    """prompt | LLM con salida estructurada obligada a la forma de `Extraccion`.

    `metodo`: "function_calling" (el más compatible vía OpenRouter), "json_schema" o
    "json_mode"; depende de lo que soporte cada modelo.
    """
    return prompt | llm.with_structured_output(Extraccion, method=metodo)


def crear_llm(modelo: str | None = None, *, temperatura: float = 0.0) -> BaseChatModel:
    """Cliente de OpenRouter (API compatible con OpenAI). Lee la configuración de `.env`."""
    from dotenv import load_dotenv
    from langchain_openai import ChatOpenAI

    load_dotenv()
    clave = os.environ.get("OPENROUTER_API_KEY")
    if not clave:
        raise ErrorConfiguracion("Falta OPENROUTER_API_KEY (ver .env.example)")
    modelo = modelo or os.environ.get("LLM_MODEL_BASICO")
    if not modelo:
        raise ErrorConfiguracion("Indica el modelo o define LLM_MODEL_BASICO en .env")
    return ChatOpenAI(
        model=modelo,
        api_key=clave,
        base_url=os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
        temperature=temperatura,
        max_retries=2,  # errores de transporte (429, 5xx, timeouts)
        timeout=30,
    )


# --------------------------------------------------------------------------- validación


def validar_trazabilidad(extraccion: Extraccion, mensajes: list[str]) -> None:
    """Cada palabra del `texto` citado debe aparecer en los mensajes.

    Se ignoran mayúsculas, tildes y signos, y se toleran faltas de ortografía mínimas: a
    veces el modelo "corrige" sin querer una falta del cliente al copiarla ("azúúcar" ->
    "azúçar") y eso no es una invención. Una palabra o número que no está en los mensajes
    sí lo es. Evidencia de que el modelo no inventó operaciones. Lanza `ErrorTrazabilidad`.
    """
    originales = set(normalizar(" ".join(mensajes)).split())
    for op in extraccion.operaciones:
        ausentes = [
            t
            for t in normalizar(op.texto).split()
            if not any(coincide_palabra(t, o) for o in originales)
        ]
        if ausentes:
            raise ErrorTrazabilidad(
                f"el texto citado no está en los mensajes ({', '.join(ausentes)}): {op.texto!r}"
            )


# --------------------------------------------------------------------------- extracción

_REINTENTABLES = (ValidationError, OutputParserException, ErrorTrazabilidad)


class Extractor:
    """Mensajes del cliente -> `Extraccion`. Créalo una vez al arrancar la app."""

    def __init__(
        self,
        cadena: Runnable,
        *,
        max_intentos: int = 3,
        version_prompt: str = PROMPT_VERSION,
        modelo: str | None = None,
    ):
        self.cadena = cadena
        self.max_intentos = max_intentos
        self.version_prompt = version_prompt
        self.modelo = modelo  # solo informativo (metadatos)

    @classmethod
    def crear(
        cls,
        datos: Datos,
        *,
        modelo: str | None = None,
        metodo: str | None = None,
        version_prompt: str = PROMPT_VERSION,
        max_intentos: int = 3,
        llm: BaseChatModel | None = None,
    ) -> Extractor:
        """Construye cliente, prompt y cadena. Pasa `llm` para inyectar un modelo (pruebas).

        `metodo` (salida estructurada): el argumento, o `LLM_METODO_SALIDA` de `.env`, o
        `function_calling`. Se lee DESPUÉS de crear el cliente, que es quien carga `.env`."""
        llm = llm or crear_llm(modelo)
        metodo = metodo or os.environ.get("LLM_METODO_SALIDA") or "function_calling"
        prompt = construir_prompt(datos.productos, datos.sinonimos, version_prompt)
        return cls(
            construir_cadena(llm, prompt, metodo),
            max_intentos=max_intentos,
            version_prompt=version_prompt,
            modelo=getattr(llm, "model_name", None) or modelo,
        )

    def extraer(self, mensajes: list[str]) -> Extraccion:
        """Como `extraer_con_uso`, sin el consumo de tokens."""
        return self.extraer_con_uso(mensajes)[0]

    def extraer_con_uso(self, mensajes: list[str]) -> tuple[Extraccion, UsoLLM]:
        """Llama al modelo y valida; reintenta con retroalimentación si la respuesta es inválida.

        Devuelve la extracción y los tokens gastados (todos los intentos). Lanza
        `ErrorExtraccion` (con `.uso`) si no logra una extracción válida.
        """
        if not mensajes or not any(m.strip() for m in mensajes):
            raise ValueError("no hay mensajes que interpretar")
        contador = UsageMetadataCallbackHandler()
        correccion = ""
        ultimo_error = ""

        def uso(intentos: int) -> UsoLLM:
            totales = list(contador.usage_metadata.values())
            return UsoLLM(
                tokens_entrada=sum(u.get("input_tokens", 0) for u in totales),
                tokens_salida=sum(u.get("output_tokens", 0) for u in totales),
                intentos=intentos,
            )

        for intento in range(1, self.max_intentos + 1):
            entrada = {"mensajes": formatear_mensajes(mensajes), "correccion": correccion}
            try:
                extraccion = self.cadena.invoke(entrada, config={"callbacks": [contador]})
                if not isinstance(extraccion, Extraccion):
                    raise OutputParserException(
                        f"respuesta de tipo inesperado: {type(extraccion).__name__}"
                    )
                validar_trazabilidad(extraccion, mensajes)
                return extraccion, uso(intento)
            except _REINTENTABLES as e:
                ultimo_error = str(e)[:500]
                log.warning(
                    "extracción inválida (intento %d/%d): %s", intento, self.max_intentos, e
                )
                correccion = (
                    "\nTu respuesta anterior fue rechazada por este error: "
                    f"{ultimo_error}\nResponde de nuevo cumpliendo exactamente el esquema, y cita "
                    "en `texto` fragmentos copiados literalmente de los mensajes."
                )
            except Exception as e:  # transporte ya reintentado por el cliente; no insistir
                log.error("fallo al llamar al modelo: %s", e)
                raise ErrorExtraccion(f"{type(e).__name__}: {e}", intento, uso(intento)) from e
        raise ErrorExtraccion(ultimo_error, self.max_intentos, uso(self.max_intentos))
