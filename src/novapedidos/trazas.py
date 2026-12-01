"""Trazas en MLflow, tolerantes a fallos.

Cada solicitud deja un árbol de spans (`interpretar` -> `extraer` / `resolver` / `calcular` /
`generar_mensaje`; las llamadas de LangChain cuelgan de `extraer`) con duración, prompt, respuesta
del LLM y tokens (autolog). La raíz agrega tags, metadata y costo (`anotar`).

Regla de oro: **MLflow es observabilidad, no una dependencia del pedido.** Por eso:

  * El arranque nunca espera a MLflow: si no responde, el trazado queda DESACTIVADO (los
    `@mlflow.trace` pasan a no hacer nada) y un hilo en segundo plano reintenta con espera creciente
    hasta lograr crear el experimento; entonces lo activa.
  * Timeouts y reintentos de HTTP cortos (por defecto MLflow espera 120 s y reintenta 7 veces).
  * La exportación de trazas es asíncrona y con cola acotada: si MLflow cae después, las trazas de
    ese lapso se pierden (se avisa en el log) pero ninguna solicitud espera ni falla.
  * Toda llamada a MLflow desde el código del pedido pasa por `anotar`, que traga las excepciones.
"""

from __future__ import annotations

import logging
import os
import threading

import httpx

log = logging.getLogger(__name__)

TIMEOUT_MLFLOW_S = 1.5
EXPERIMENTO_POR_OMISION = "novapedidos"
ESPERA_INICIAL_S = 2.0
ESPERA_MAXIMA_S = 30.0

# Valores que acortan la espera de MLflow ante un servidor caído (setdefault: el entorno manda).
_LIMITES_MLFLOW = {
    "MLFLOW_HTTP_REQUEST_TIMEOUT": "3",  # s por petición (por defecto 120)
    "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "0",  # (por defecto 7, con espera exponencial)
    "MLFLOW_ASYNC_TRACE_LOGGING_RETRY_TIMEOUT": "10",  # s que se reintenta exportar (500)
    "MLFLOW_ENABLE_ASYNC_TRACE_LOGGING": "true",  # exportar fuera del hilo de la solicitud
    "MLFLOW_DISABLE_AGENT_HINT": "1",
}


def mlflow_disponible(uri: str | None, timeout: float = TIMEOUT_MLFLOW_S) -> bool:
    """GET {uri}/health con timeout corto. Cualquier error o status != 200 cuenta como caído."""
    if not uri:
        return False
    try:
        return httpx.get(f"{uri.rstrip('/')}/health", timeout=timeout).status_code == 200
    except httpx.HTTPError:
        return False


def anotar(
    *,
    tags: dict | None = None,
    metadata: dict | None = None,
    request_id: str | None = None,
) -> None:
    """`mlflow.update_current_trace` que jamás lanza. Agrega la clave si no existe y la actualiza
    si ya existe. Los valores se convierten a texto (MLflow solo admite `str`); `None` se omite."""

    def texto(d: dict | None) -> dict[str, str] | None:
        return {k: str(v) for k, v in (d or {}).items() if v is not None} or None

    try:
        import mlflow

        mlflow.update_current_trace(
            tags=texto(tags), metadata=texto(metadata), client_request_id=request_id
        )
    except Exception:
        log.debug("no se pudo anotar la traza", exc_info=True)


class Trazado:
    """Estado del trazado: activo o esperando a que MLflow responda. Se crea con `configurar`."""

    def __init__(self, uri: str | None, experimento: str):
        self.uri = uri
        self.experimento = experimento
        self.activo = False
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None

    # -- ciclo de vida

    def _conectar(self) -> bool:
        """Crea/selecciona el experimento y activa el trazado. Nunca lanza."""
        if not mlflow_disponible(self.uri):
            return False
        try:
            import mlflow

            mlflow.set_experiment(self.experimento)
            mlflow.tracing.enable()
        except Exception:
            log.warning("MLflow responde pero no se pudo preparar el experimento", exc_info=True)
            return False
        self.activo = True
        log.info("trazas activas: %s, experimento %r", self.uri, self.experimento)
        return True

    def _reintentar(self) -> None:
        espera = ESPERA_INICIAL_S
        while not self._parar.wait(espera):
            if self._conectar():
                return
            espera = min(espera * 2, ESPERA_MAXIMA_S)

    def iniciar(self) -> None:
        import mlflow

        if self.uri:
            mlflow.set_tracking_uri(self.uri)  # no abre conexión (y reinicia el trazador)
        # Después de fijar la URI: cambiarla vuelve a activar el trazado. Hasta saber que hay a
        # dónde enviar las trazas, los `@mlflow.trace` no hacen nada.
        mlflow.tracing.disable()
        if not self.uri:
            log.warning("MLFLOW_TRACKING_URI sin definir: las trazas quedan desactivadas")
            return
        if self._conectar():
            return
        log.warning("MLflow no disponible en %s: se reintentará en segundo plano", self.uri)
        self._hilo = threading.Thread(target=self._reintentar, name="mlflow-reintento", daemon=True)
        self._hilo.start()

    def detener(self) -> None:
        self._parar.set()
        if self._hilo is not None:
            self._hilo.join(timeout=ESPERA_INICIAL_S)


def configurar(uri: str | None = None, experimento: str | None = None) -> Trazado:
    """Configura MLflow desde el entorno (`MLFLOW_TRACKING_URI`, `MLFLOW_EXPERIMENT_NAME`) o los
    argumentos y activa el autolog de LangChain. No bloquea ni lanza si MLflow está caído."""
    for clave, valor in _LIMITES_MLFLOW.items():
        os.environ.setdefault(clave, valor)
    uri = uri if uri is not None else (os.environ.get("MLFLOW_TRACKING_URI") or None)
    experimento = experimento or os.environ.get("MLFLOW_EXPERIMENT_NAME") or EXPERIMENTO_POR_OMISION
    trazado = Trazado(uri, experimento)
    try:
        import mlflow.langchain

        mlflow.langchain.autolog()  # prompt, respuesta, modelo y tokens de cada llamada
        trazado.iniciar()
    except Exception:
        log.exception("no se pudieron configurar las trazas; el servicio sigue sin ellas")
    return trazado
