"""Evaluación automática con `mlflow.genai.evaluate`: datos, `predict_fn` y scorers.

Piezas:
  * `a_formato_mlflow`: cada caso del `.jsonl` -> {inputs, expectations}.
  * `construir_predict_fn`: llama al PIPELINE directamente (sin HTTP), recibe la configuración
    (modelo, versión del prompt, arquitectura) y nunca lanza: una excepción se devuelve como
    respuesta con `estado="error"` para que los scorers la cuenten como fallo.
  * Scorers de código (`@scorer`): exactitud por campo, escalamiento, datos inventados, y
    observabilidad (tokens, costo y latencia leídos de la traza).
  * Juez LLM (`Guidelines`) SOLO para `mensaje_cliente`, el único campo sin respuesta exacta.

El esperado de los casos NO sale de este sistema (ver `scripts/construir_casos_propios.py`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from mlflow.entities import Feedback
from mlflow.genai.scorers import Guidelines, scorer

log = logging.getLogger(__name__)

RAIZ = Path(__file__).resolve().parents[2]
DATASETS = {
    "dev": RAIZ / "ejemplos" / "mensajes_dev.jsonl",  # para iterar el prompt
    "propios": RAIZ / "eval" / "casos_propios.jsonl",  # solo para medir
    "reserva": RAIZ / "eval" / "casos_reserva.jsonl",  # reservado: no se mira hasta el final
}
METODOS = ("function_calling", "json_schema", "json_mode")  # salida estructurada
ARQUITECTURAS = ("extraccion_reglas",)  # LLM interpreta + reglas deterministas calculan
MODELO_JUEZ_POR_OMISION = "LLM_MODEL_MAYOR"  # variable de .env con el id de OpenRouter


# --------------------------------------------------------------------------- datos


def cargar_casos(nombre_o_ruta: str | Path) -> list[dict]:
    ruta = DATASETS.get(str(nombre_o_ruta), Path(nombre_o_ruta))
    if not ruta.exists():
        raise FileNotFoundError(
            f"No existe {ruta}. "
            + (
                "El conjunto 'reserva' aún no se ha creado (es para la evaluación final)."
                if str(nombre_o_ruta) == "reserva"
                else ""
            )
        )
    return [json.loads(x) for x in ruta.read_text(encoding="utf-8").splitlines() if x.strip()]


def hash_archivo(ruta: Path) -> str:
    return hashlib.sha256(ruta.read_bytes()).hexdigest()[:12]


def a_formato_mlflow(caso: dict) -> dict:
    """Un caso del `.jsonl` -> registro de `mlflow.genai.evaluate`.

    `inputs.mensaje` es el texto unido (para leer y para el juez); `inputs.mensajes` conserva la
    lista original, que es lo que recibe el pipeline (varios mensajes cuentan distinto que uno).
    `caso_id` y `tipo` viajan en `inputs` porque MLflow no admite otras columnas.
    """
    e = caso["entrada"]
    return {
        "inputs": {
            "caso_id": caso["id"],
            "tipo": caso["tipo"],
            "cliente_id": e["cliente_id"],
            "fecha_hora": e["fecha_hora"],
            "mensaje": "\n".join(e["mensajes"]),
            "mensajes": list(e["mensajes"]),
        },
        # El esperado completo. MLflow rechaza valores None en `expectations`: `fecha_entrega: null`
        # (fuera de alcance) se omite, y en los scorers una clave ausente significa "null".
        "expectations": {k: v for k, v in caso["esperado"].items() if v is not None},
    }


def cargar_dataset(nombre: str, ids: list[str] | None = None) -> list[dict]:
    casos = cargar_casos(nombre)
    if ids:
        casos = [c for c in casos if c["id"] in ids]
    return [a_formato_mlflow(c) for c in casos]


# --------------------------------------------------------------------------- predict_fn


@dataclass(frozen=True)
class ConfigEval:
    """Lo que define una corrida y debe quedar registrado para poder repetirla."""

    modelo: str
    prompt: str = "v1"
    arquitectura: str = "extraccion_reglas"
    max_intentos: int = 3
    metodo: str = "function_calling"  # cómo se fuerza la salida estructurada: ver Extractor

    def __post_init__(self):
        if self.arquitectura not in ARQUITECTURAS:
            raise ValueError(f"arquitectura desconocida: {self.arquitectura} ({ARQUITECTURAS})")
        if self.metodo not in METODOS:
            raise ValueError(f"método desconocido: {self.metodo} ({METODOS})")

    def a_dict(self) -> dict:
        return asdict(self)


def respuesta_de_error(excepcion: BaseException) -> dict:
    """Forma de una respuesta cuando el pipeline lanzó una excepción."""
    return {
        "estado": "error",
        "error": f"{type(excepcion).__name__}: {excepcion}",
        "lineas": [],
        "total": 0.0,
        "fecha_entrega": None,
        "sustituciones": [],
        "pendientes": [],
        "motivos_revision": [],
        "mensaje_cliente": None,
    }


def construir_predict_fn(config: ConfigEval, deps=None) -> Callable[..., dict]:
    """`predict_fn(**inputs) -> dict`. Crea el pipeline UNA vez (cliente HTTP, catálogo, prompt)."""
    from .datos import cargar_datos
    from .extractor import Extractor
    from .mensaje import Redactor
    from .pipeline import Dependencias, interpretar_con_metadatos
    from .precios import consultar_precio
    from .schemas import Solicitud

    if deps is None:
        datos = cargar_datos()
        extractor = Extractor.crear(
            datos,
            modelo=config.modelo,
            metodo=config.metodo,
            version_prompt=config.prompt,
            max_intentos=config.max_intentos,
        )
        base = os.environ.get("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1"
        deps = Dependencias(
            datos,
            extractor,
            Redactor.desde_entorno(datos.productos),
            consultar_precio(config.modelo, base),  # para registrar el costo en cada traza
        )

    def predict_fn(
        cliente_id: str,
        fecha_hora: str,
        mensaje: str = "",
        mensajes: list[str] | None = None,
        caso_id: str | None = None,
        tipo: str | None = None,
    ) -> dict:
        try:
            solicitud = Solicitud(
                cliente_id=cliente_id,
                fecha_hora=datetime.fromisoformat(fecha_hora),
                mensajes=mensajes or [mensaje],
            )
            respuesta = interpretar_con_metadatos(solicitud, deps, request_id=caso_id).respuesta
            return respuesta.model_dump(mode="json")
        except Exception as e:  # el pipeline no debería lanzar; si lo hace, es un fallo del caso
            log.exception("el pipeline lanzó una excepción en %s", caso_id)
            return respuesta_de_error(e)

    return predict_fn


# --------------------------------------------------------------------------- scorers de código


def _ok(valor: bool, razon: str = "") -> Feedback:
    return Feedback(value=bool(valor), rationale=razon or ("coincide" if valor else "difiere"))


def _lineas(d: dict) -> dict[str, int]:
    return {ln["sku"]: ln["cantidad"] for ln in d.get("lineas") or []}


def _pendientes(d: dict) -> list[tuple]:
    return sorted((p["motivo"], tuple(p.get("opciones") or ())) for p in d.get("pendientes") or [])


def _sustituciones(d: dict) -> list[tuple]:
    return sorted(
        (s["sku_solicitado"], s["sku_entregado"], s["cantidad"])
        for s in d.get("sustituciones") or []
    )


def comparar(obtenido: dict, esperado: dict) -> dict[str, tuple[bool, str]]:
    """Comparación campo por campo (función pura, probada sin MLflow). Cada valor es
    (coincide, explicación)."""
    e, o = esperado, obtenido
    resultado = {
        "estado": (
            o.get("estado") == e["estado"],
            f"obtuvo {o.get('estado')}, esperaba {e['estado']}",
        ),
        "lineas": (
            _lineas(o) == _lineas(e),
            f"obtuvo {_lineas(o)}, esperaba {_lineas(e)}",
        ),
        "total": (o.get("total") == e["total"], f"obtuvo {o.get('total')}, esperaba {e['total']}"),
        "fecha": (
            o.get("fecha_entrega") == e.get("fecha_entrega"),
            f"obtuvo {o.get('fecha_entrega')}, esperaba {e.get('fecha_entrega')}",
        ),
        "sustituciones": (
            _sustituciones(o) == _sustituciones(e),
            f"obtuvo {_sustituciones(o)}, esperaba {_sustituciones(e)}",
        ),
        "pendientes": (
            _pendientes(o) == _pendientes(e),
            f"obtuvo {_pendientes(o)}, esperaba {_pendientes(e)}",
        ),
        "motivos": (
            sorted(o.get("motivos_revision") or []) == sorted(e["motivos_revision"]),
            f"obtuvo {sorted(o.get('motivos_revision') or [])}, "
            f"esperaba {sorted(e['motivos_revision'])}",
        ),
    }
    return resultado


def exactitud_producto(obtenido: dict, esperado: dict) -> float:
    """Jaccard entre los skus entregados y los esperados (1.0 si ambos están vacíos)."""
    a, b = set(_lineas(obtenido)), set(_lineas(esperado))
    return 1.0 if not (a | b) else len(a & b) / len(a | b)


def exactitud_cantidad(obtenido: dict, esperado: dict) -> float:
    """De los skus esperados, qué fracción llegó con la cantidad correcta (1.0 si no hay skus)."""
    esp, obt = _lineas(esperado), _lineas(obtenido)
    return 1.0 if not esp else sum(obt.get(s) == n for s, n in esp.items()) / len(esp)


def datos_inventados(obtenido: dict, esperado: dict) -> list[str]:
    """Qué hay en la respuesta que ni el mensaje ni las políticas justifican (esperado como regla):
    líneas con un sku que no debía estar, o un pedido cuando no había ninguno."""
    inventado = []
    permitidos = set(_lineas(esperado))
    for s in (
        esperado.get("sustituciones") or []
    ):  # justificadas por el ESPERADO, no por lo obtenido
        permitidos.add(s["sku_entregado"])
    for sku in _lineas(obtenido):
        if sku not in permitidos:
            inventado.append(f"línea con sku {sku} que no estaba en el pedido")
    if esperado["estado"] == "fuera_de_alcance" and obtenido.get("estado") not in (
        "fuera_de_alcance",
        "error",
    ):
        inventado.append("armó un pedido donde no había ninguno")
    return inventado


@scorer
def sin_error(outputs: dict) -> Feedback:
    return _ok("error" not in outputs, outputs.get("error", "el pipeline respondió"))


@scorer
def estado_correcto(outputs: dict, expectations: dict) -> Feedback:
    return _ok(*comparar(outputs, expectations)["estado"])


@scorer
def total_correcto(outputs: dict, expectations: dict) -> Feedback:
    return _ok(*comparar(outputs, expectations)["total"])


@scorer
def lineas_correctas(outputs: dict, expectations: dict) -> Feedback:
    return _ok(*comparar(outputs, expectations)["lineas"])


@scorer
def fecha_correcta(outputs: dict, expectations: dict) -> Feedback:
    return _ok(*comparar(outputs, expectations)["fecha"])


@scorer
def sustituciones_correctas(outputs: dict, expectations: dict) -> Feedback:
    return _ok(*comparar(outputs, expectations)["sustituciones"])


@scorer
def pendientes_correctos(outputs: dict, expectations: dict) -> Feedback:
    return _ok(*comparar(outputs, expectations)["pendientes"])


@scorer
def motivos_correctos(outputs: dict, expectations: dict) -> Feedback:
    return _ok(*comparar(outputs, expectations)["motivos"])


@scorer
def exactitud_de_producto(outputs: dict, expectations: dict) -> float:
    return exactitud_producto(outputs, expectations)


@scorer
def exactitud_de_cantidad(outputs: dict, expectations: dict) -> float:
    return exactitud_cantidad(outputs, expectations)


@scorer
def escalamiento_correcto(outputs: dict, expectations: dict) -> Feedback:
    """¿Escaló a revisión humana exactamente cuando debía? (ni de más ni de menos)"""
    debe = expectations["estado"] == "requiere_revision"
    hizo = outputs.get("estado") == "requiere_revision"
    return _ok(debe == hizo, f"debía escalar={debe}, escaló={hizo}")


@scorer
def sin_datos_inventados(outputs: dict, expectations: dict) -> Feedback:
    inventado = datos_inventados(outputs, expectations)
    return _ok(not inventado, "; ".join(inventado) or "nada inventado")


@scorer
def pedido_exacto(outputs: dict, expectations: dict) -> Feedback:
    """Todos los campos exactos a la vez (el mensaje al cliente no cuenta aquí)."""
    malos = [k for k, (ok, _) in comparar(outputs, expectations).items() if not ok]
    return _ok(not malos, ("difiere en: " + ", ".join(malos)) if malos else "pedido idéntico")


def _de_la_traza(trace, clave: str) -> Any:
    if trace is None:
        return None
    return (trace.info.trace_metadata or {}).get(clave) or (trace.info.tags or {}).get(clave)


@scorer
def extraccion_valida(trace) -> Feedback:
    """El LLM produjo una extracción válida (no cayó al respaldo de revisión humana)."""
    return _ok(_de_la_traza(trace, "extraccion_fallida") != "true", "según la traza")


@scorer
def tokens_total(trace) -> int:
    return int(_de_la_traza(trace, "tokens_total") or 0)


@scorer
def costo_usd(trace) -> float:
    return float(_de_la_traza(trace, "costo_usd") or 0.0)


@scorer
def latencia_s(trace) -> float:
    return float(_de_la_traza(trace, "latencia_total_s") or 0.0)


@scorer
def latencia_llm_s(trace) -> float:
    """Parte de la latencia que es la llamada al LLM (etapa `extraer`, con sus reintentos)."""
    return float(_de_la_traza(trace, "latencia_extraer_s") or 0.0)


SCORERS_DE_CODIGO = [
    sin_error,
    estado_correcto,
    total_correcto,
    lineas_correctas,
    fecha_correcta,
    sustituciones_correctas,
    pendientes_correctos,
    motivos_correctos,
    exactitud_de_producto,
    exactitud_de_cantidad,
    escalamiento_correcto,
    sin_datos_inventados,
    pedido_exacto,
    extraccion_valida,
    tokens_total,
    costo_usd,
    latencia_s,
    latencia_llm_s,
]


# --------------------------------------------------------------------------- análisis de errores


def operaciones_de_traza(trace) -> tuple[list[dict], dict]:
    """(operaciones que extrajo el LLM, uso) leídas del span `extraer` de la traza."""
    for span in trace.data.spans:
        if span.name == "extraer" and span.outputs:
            salida = span.outputs
            extraccion, uso = (salida[0], salida[1]) if isinstance(salida, list) else (salida, {})
            return list(extraccion.get("operaciones") or []), uso
    return [], {}


def clasificar_fallo(
    esperado: dict, obtenido: dict, operaciones: list[dict], extraccion_fallida: bool
) -> tuple[str, str, str]:
    """Primera clasificación de un caso fallido: (categoría, origen probable, pista).

    Es una heurística para ordenar la lectura de las trazas, NO un veredicto: la causa se confirma
    mirando la extracción del LLM (`operaciones`) contra lo que el esperado implica. El origen es
    `LLM` (interpretó mal), `resolucion` (el LLM propuso bien y el resolutor lo cambió),
    `reglas` (cálculo determinista), `esperado` (sospecha del caso) o `desconocido`.
    """
    if extraccion_fallida:
        return (
            "llm_sin_extraccion",
            "LLM",
            "tras los reintentos el LLM no produjo una extracción válida",
        )
    esp_skus, obt_skus = set(_lineas(esperado)), set(_lineas(obtenido))
    candidatos_llm = {c for op in operaciones for c in op.get("candidatos") or []}

    # Falso ambiguo: el sistema preguntó por una ambigüedad que el esperado no tiene. Si el LLM
    # había propuesto UN candidato dentro de esas opciones, la decisión la tomó la resolución.
    for p in obtenido.get("pendientes") or []:
        esperaba_ambiguo = any(
            q["motivo"] == "producto_ambiguo" and set(q["opciones"]) == set(p["opciones"])
            for q in esperado.get("pendientes") or []
        )
        if p["motivo"] != "producto_ambiguo" or esperaba_ambiguo:
            continue
        unicos = [
            op
            for op in operaciones
            if len(op.get("candidatos") or []) == 1 and op["candidatos"][0] in p["opciones"]
        ]
        return (
            "falso_ambiguo",
            "resolucion" if unicos else "LLM",
            f"marcó ambiguo {p['opciones']}; el esperado entrega {sorted(esp_skus)}; "
            f"candidatos del LLM: {[op.get('candidatos') for op in operaciones]}",
        )
    if esperado["estado"] == "fuera_de_alcance" or obtenido.get("estado") == "fuera_de_alcance":
        if esperado["estado"] != obtenido.get("estado"):
            return (
                "alcance",
                "LLM",
                f"esperaba {esperado['estado']}, obtuvo {obtenido.get('estado')}",
            )
    for p in esperado.get("pendientes") or []:
        if p["motivo"] == "producto_ambiguo" and set(p["opciones"]) & obt_skus:
            return (
                "ambiguo_omitido",
                "LLM",
                f"eligió {sorted(set(p['opciones']) & obt_skus)} sin preguntar",
            )
    if esp_skus != obt_skus:
        faltan, sobran = sorted(esp_skus - obt_skus), sorted(obt_skus - esp_skus)
        origen = "LLM" if any(s in candidatos_llm for s in sobran) else "resolucion"
        return (
            "producto_equivocado",
            origen,
            f"faltan {faltan}, sobran {sobran}; candidatos LLM {sorted(candidatos_llm)}",
        )
    if _lineas(esperado) != _lineas(obtenido):
        return (
            "cantidad_o_unidad",
            "LLM",
            f"obtuvo {_lineas(obtenido)}, esperaba {_lineas(esperado)}",
        )
    if _pendientes(esperado) != _pendientes(obtenido):
        motivos_esp = {p["motivo"] for p in esperado.get("pendientes") or []}
        motivos_obt = {p["motivo"] for p in obtenido.get("pendientes") or []}
        if "producto_ambiguo" in motivos_esp and "producto_no_existe" in motivos_obt:
            vacias = [op.get("producto") for op in operaciones if not op.get("candidatos")]
            return (
                "llm_sin_candidatos",
                "LLM",
                f"el esperado es ambiguo pero el LLM no propuso candidatos para {vacias}",
            )
        if motivos_esp - motivos_obt and len(obtenido.get("pendientes") or []) < len(
            esperado.get("pendientes") or []
        ):
            return (
                "operacion_omitida",
                "LLM",
                f"faltan pendientes {sorted(motivos_esp - motivos_obt)}: el LLM pudo no extraer "
                f"esa mención ({len(operaciones)} operaciones extraídas)",
            )
        return (
            "pendientes",
            "desconocido",
            f"obtuvo {_pendientes(obtenido)}, esperaba {_pendientes(esperado)}",
        )
    return (
        "reglas_o_esperado",
        "desconocido",
        "mismas líneas y pendientes; revisar total/fecha/crédito",
    )


# --------------------------------------------------------------------------- juez LLM (mensaje)

CONTEXTO_JUEZ = " ".join(
    [
        "Evalúa SOLO el campo `mensaje_cliente` de la respuesta (el texto que se envía al tendero",
        "por WhatsApp). El resto de los campos (`estado`, `lineas`, `total`, `fecha_entrega`,",
        "`sustituciones`, `pendientes`, `motivos_revision`, `nombres_de_producto`) es el pedido ya",
        "calculado y es la verdad de referencia: no lo califiques, úsalo para comprobar.",
        "IMPORTANTE: este es UN criterio entre varios, calificados por separado. Juzga únicamente",
        "lo que dice el criterio de abajo; si el mensaje tiene otro defecto que no menciona,",
        "(otro tono, otro monto, otra fecha), ignóralo: otro criterio lo califica.",
    ]
)

GUIDELINES_MENSAJE = {
    "juez_tono": " ".join(
        [
            "El mensaje está escrito en español, con tono cordial y respetuoso, es breve (no más",
            "de 10 líneas), claro para un tendero y no incluye JSON, códigos internos ni lenguaje",
            "técnico.",
        ]
    ),
    "juez_sin_promesas": " ".join(
        [
            "El mensaje no promete ni da por seguro entregar lo pendiente: ningún producto",
            "de `pendientes` (agotado sin sustituto, ambiguo, inexistente o de cantidad no",
            "convertible) se presenta como incluido en el pedido. Solo confirma las `lineas` y las",
            "`sustituciones`.",
        ]
    ),
    "juez_montos_fieles": " ".join(
        [
            "Todo precio, monto, cantidad y fecha que dice el mensaje coincide con `lineas`,",
            "`total`, `sustituciones` y `fecha_entrega`. Los nombres de producto pueden venir de",
            "`lineas`, `sustituciones` o `pendientes` (ver `nombres_de_producto`) y las unidades",
            "de venta (fardo, caja, display, quintal) son las del catálogo: no son otro dato.",
            "Puede citar entre « » lo que escribió el cliente (`texto` de `pendientes`) con su",
            "cantidad original. No menciona descuentos, precios, totales ni fechas que no estén",
            "en el pedido. Si no hay `fecha_entrega`, el mensaje no promete ninguna fecha.",
        ]
    ),
    "juez_asesor": " ".join(
        [
            "Coherencia con el `estado`: si es `requiere_revision`, el mensaje dice que un asesor",
            "revisará o confirmará el pedido y NO afirma que ya está confirmado; si es",
            "`confirmado`, no dice que necesita revisión; si es `fuera_de_alcance`, no inventa un",
            "pedido (puede invitar a hacer uno o a consultar con un asesor).",
        ]
    ),
}


def modelo_del_juez(modelo: str | None = None) -> str:
    """URI de MLflow para el juez vía OpenRouter: `openrouter:/<id>`. MLflow lo resuelve con su
    proveedor nativo y lee `OPENROUTER_API_KEY` del entorno (no hace falta LiteLLM)."""
    modelo = modelo or os.environ.get(MODELO_JUEZ_POR_OMISION)
    if not modelo:
        raise RuntimeError(f"Indica --juez o define {MODELO_JUEZ_POR_OMISION} en .env")
    return modelo if ":/" in modelo else f"openrouter:/{modelo}"


@lru_cache(maxsize=1)
def _nombres_de_catalogo() -> dict[str, str]:
    from .datos import cargar_datos

    return {sku: p.nombre for sku, p in cargar_datos().productos.items()}


def enriquecer_para_juez(outputs: dict) -> dict:
    """La respuesta solo trae skus; el mensaje habla de nombres. Se agrega `nombres_de_producto`
    (sku -> nombre del catálogo) para que el juez pueda comprobar que el mensaje no inventa
    productos. (Sin esto, un juez razonable reprueba nombres que no ve en las líneas.)"""
    skus = {ln["sku"] for ln in outputs.get("lineas") or []}
    for s in outputs.get("sustituciones") or []:
        skus |= {s["sku_solicitado"], s["sku_entregado"]}
    for p in outputs.get("pendientes") or []:
        skus |= set(p.get("opciones") or [])
    nombres = _nombres_de_catalogo()
    return {**outputs, "nombres_de_producto": {s: nombres.get(s, "?") for s in sorted(skus)}}


def _scorer_juez(nombre: str, guideline: Guidelines):
    @scorer(name=nombre)
    def juez(inputs: dict, outputs: dict):
        return guideline(inputs=inputs, outputs=enriquecer_para_juez(outputs))

    return juez


def scorers_juez(modelo: str | None = None) -> list:
    uri = modelo_del_juez(modelo)
    return [
        _scorer_juez(
            nombre,
            Guidelines(
                name=nombre,
                guidelines=[CONTEXTO_JUEZ, texto],
                model=uri,
                inference_params={"temperature": 0},
            ),
        )
        for nombre, texto in GUIDELINES_MENSAJE.items()
    ]


def crear_scorers(con_juez: bool = True, modelo_juez: str | None = None) -> list:
    return [*SCORERS_DE_CODIGO, *(scorers_juez(modelo_juez) if con_juez else [])]
