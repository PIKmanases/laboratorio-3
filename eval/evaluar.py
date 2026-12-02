"""Evalúa el sistema sobre un conjunto de casos y califica cada respuesta con MLflow.

Uso:
    .venv/bin/python eval/evaluar.py --dataset propios --prompt v1
    .venv/bin/python eval/evaluar.py --dataset dev --repeticiones 3        # mide la variabilidad
    .venv/bin/python eval/evaluar.py --dataset propios --sin-juez          # sin gastar en el juez

Qué hace: convierte los .jsonl a {inputs, expectations}, corre el PIPELINE (no la API HTTP) con
`predict_fn`, califica con scorers de código (exactitud por campo, escalamiento, datos inventados,
tokens/costo/latencia desde la traza) y con un juez LLM solo para `mensaje_cliente`. Cada
repetición es una corrida de MLflow con sus parámetros (conjunto y su hash, modelo, prompt y su
hash, arquitectura, juez, commit). Con `--repeticiones > 1` agrega una corrida de variabilidad.

Cuesta dinero (LLM real vía OpenRouter). El conjunto `reserva` está reservado para la evaluación
final y no existe aún; `propios` NO se usa para ajustar el prompt (ver eval/README.md).
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

import mlflow  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

load_dotenv(RAIZ / ".env")

from novapedidos import evaluacion_mlflow as ev  # noqa: E402
from novapedidos.extractor import DIR_PROMPTS  # noqa: E402
from novapedidos.trazas import mlflow_disponible  # noqa: E402

LOCAL = RAIZ / "eval" / ".mlflow"  # almacén local si no hay servidor (en .gitignore)


def _git() -> str:
    try:
        corto = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=RAIZ, text=True
        )
        sucio = subprocess.check_output(["git", "status", "--porcelain"], cwd=RAIZ, text=True)
        return corto.strip() + ("+cambios" if sucio.strip() else "")
    except Exception:
        return "desconocido"


def _hash_prompt(version: str) -> str:
    import hashlib

    archivos = sorted(DIR_PROMPTS.glob(f"extraccion_{version}*"))
    if not archivos:
        disponibles = sorted(
            {p.name.split("_")[1].split(".")[0] for p in DIR_PROMPTS.glob("extraccion_v*")}
        )
        raise SystemExit(f"No existe el prompt {version!r}. Disponibles: {', '.join(disponibles)}")
    h = hashlib.sha256()
    for a in archivos:
        h.update(a.read_bytes())
    return h.hexdigest()[:12]


def configurar_mlflow(uri: str | None, experimento: str) -> str:
    """Servidor si responde; si no, un sqlite local (sin tocar la carpeta actual)."""
    uri = uri or os.environ.get("MLFLOW_TRACKING_URI")
    if uri and mlflow_disponible(uri):
        mlflow.set_tracking_uri(uri)
        mlflow.set_experiment(experimento)
        return uri
    LOCAL.mkdir(parents=True, exist_ok=True)
    uri_local = f"sqlite:///{LOCAL / 'mlflow.db'}"
    mlflow.set_tracking_uri(uri_local)
    if mlflow.get_experiment_by_name(experimento) is None:
        mlflow.create_experiment(experimento, artifact_location=str(LOCAL / "artifacts"))
    mlflow.set_experiment(experimento)
    print(f"(sin servidor MLflow en {uri!r}: se usa el almacén local {LOCAL})")
    return uri_local


def _metricas(res) -> dict[str, float]:
    return {k: float(v) for k, v in res.metrics.items()}


def _simple(v):
    """numpy/pandas -> tipos de Python (para guardar en JSON)."""
    if hasattr(v, "item"):
        v = v.item()
    return v


def _filas(res) -> dict[str, dict[str, object]]:
    """caso_id -> {scorer: valor, estado_obtenido: ...} de una corrida."""
    df = res.result_df
    valores = [c for c in df.columns if c.endswith("/value")]
    salida = {}
    for _, fila in df.iterrows():
        datos = {c[: -len("/value")]: _simple(fila[c]) for c in valores}
        respuesta = fila.get("response")
        datos["estado_obtenido"] = respuesta.get("estado") if isinstance(respuesta, dict) else None
        salida[fila["client_request_id"]] = datos
    return salida


def evaluar(args) -> dict:
    nombre_modelo = args.modelo or os.environ["LLM_MODEL_BASICO"]
    config = ev.ConfigEval(
        modelo=nombre_modelo,
        prompt=args.prompt,
        arquitectura=args.arquitectura,
        metodo=args.metodo,
    )
    ruta = ev.DATASETS[args.dataset]
    datos = ev.cargar_dataset(args.dataset, args.ids)
    juez = None if args.sin_juez else ev.modelo_del_juez(args.juez)
    uri = configurar_mlflow(args.tracking_uri, args.experimento)
    os.environ["MLFLOW_GENAI_EVAL_MAX_WORKERS"] = str(args.workers)
    mlflow.langchain.autolog()  # prompt y respuesta de cada llamada al LLM, dentro de la traza

    params = {
        "dataset": args.dataset,
        "dataset_archivo": str(ruta.relative_to(RAIZ)),
        "dataset_hash": ev.hash_archivo(ruta),
        "casos": len(datos),
        **config.a_dict(),
        "prompt_hash": _hash_prompt(args.prompt),
        "temperatura": 0.0,
        "juez": juez or "ninguno",
        "mensaje_llm": os.environ.get("MENSAJE_LLM", "false"),
        "commit": _git(),
        "mlflow": mlflow.__version__,
        "repeticiones": args.repeticiones,
    }
    base = f"{args.dataset}-{args.prompt}-{nombre_modelo.split('/')[-1]}"
    if args.metodo != "function_calling":
        base += f"-{args.metodo}"
    grupo = datetime.now().strftime("%Y%m%d-%H%M%S")
    print(f"MLflow: {uri}\nparámetros: {json.dumps(params, ensure_ascii=False)}\n")

    metricas_por_rep, filas_por_rep, runs = [], [], []
    for i in range(1, args.repeticiones + 1):
        predict_fn = ev.construir_predict_fn(config)
        with mlflow.start_run(run_name=f"{base}-rep{i}-{grupo}") as run:
            mlflow.log_params({**params, "repeticion": i})
            mlflow.set_tags({"grupo": grupo, "tipo_corrida": "evaluacion"})
            res = mlflow.genai.evaluate(
                data=datos,
                scorers=ev.crear_scorers(not args.sin_juez, args.juez),
                predict_fn=predict_fn,
            )
            runs.append(run.info.run_id)
        metricas_por_rep.append(_metricas(res))
        filas_por_rep.append(_filas(res))
        resumen = {
            k.removesuffix("/mean"): v
            for k, v in metricas_por_rep[-1].items()
            if k.endswith("/mean")
        }
        print(f"\n== repetición {i}/{args.repeticiones}  run={run.info.run_id}")
        for k in sorted(resumen):
            print(
                f"   {k:<28} {resumen[k]:.6f}"
                if k == "costo_usd"
                else f"   {k:<28} {resumen[k]:.3f}"
            )

    variabilidad = _variabilidad(metricas_por_rep, filas_por_rep)
    if args.repeticiones > 1:
        with mlflow.start_run(run_name=f"{base}-variabilidad-{grupo}"):
            mlflow.log_params({**params, "repeticion": "todas"})
            mlflow.set_tags({"grupo": grupo, "tipo_corrida": "variabilidad"})
            for k, v in variabilidad["metricas"].items():
                mlflow.log_metrics({f"{k}_media": v["media"], f"{k}_desv": v["desv"]})
            mlflow.log_metric("casos_inestables", len(variabilidad["inestables"]))
        _imprimir_variabilidad(variabilidad)

    salida = {
        "parametros": params,
        "runs": runs,
        "grupo": grupo,
        "metricas_por_repeticion": metricas_por_rep,
        "filas_por_repeticion": filas_por_rep,  # caso -> valores, por repetición
        "variabilidad": variabilidad,
        "fallos": _fallos(filas_por_rep),
    }
    destino = Path(args.salida) if args.salida else RAIZ / "eval" / "resultados" / f"{base}.json"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(
        json.dumps(salida, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )
    print(f"\nresumen en {destino}")
    return salida


def _fallos(filas_por_rep: list[dict]) -> dict[str, list[str]]:
    """caso -> en qué repeticiones NO fue exacto (para el análisis de errores)."""
    fallos = defaultdict(list)
    for i, filas in enumerate(filas_por_rep, 1):
        for caso, f in filas.items():
            if f.get("pedido_exacto") not in (True, "yes", 1, 1.0):
                fallos[caso].append(f"rep{i}")
    return dict(sorted(fallos.items()))


def _variabilidad(metricas_por_rep: list[dict], filas_por_rep: list[dict]) -> dict:
    metricas = {}
    for k in sorted(metricas_por_rep[0]):
        if not k.endswith("/mean"):
            continue
        xs = [m[k] for m in metricas_por_rep if k in m]
        metricas[k.removesuffix("/mean")] = {
            "media": statistics.mean(xs),
            "desv": statistics.stdev(xs) if len(xs) > 1 else 0.0,
            "min": min(xs),
            "max": max(xs),
        }
    inestables = {}
    for caso in filas_por_rep[0]:
        resultados = [bool(f[caso].get("pedido_exacto")) for f in filas_por_rep if caso in f]
        if len(set(resultados)) > 1:
            inestables[caso] = resultados
    return {"repeticiones": len(filas_por_rep), "metricas": metricas, "inestables": inestables}


def _imprimir_variabilidad(v: dict) -> None:
    print(f"\n== variabilidad entre {v['repeticiones']} repeticiones")
    print(f"   {'métrica':<28} {'media':>7} {'desv':>7} {'min':>7} {'max':>7}")
    for k, m in v["metricas"].items():
        print(f"   {k:<28} {m['media']:>7.3f} {m['desv']:>7.3f} {m['min']:>7.3f} {m['max']:>7.3f}")
    print(
        f"   casos inestables (pedido_exacto cambia entre corridas): {v['inestables'] or 'ninguno'}"
    )


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--dataset", choices=list(ev.DATASETS), required=True)
    ap.add_argument(
        "--modelo", default=None, help="id de OpenRouter (por omisión LLM_MODEL_BASICO)"
    )
    ap.add_argument("--prompt", default="v1", help="versión del prompt de extracción")
    ap.add_argument("--arquitectura", default="extraccion_reglas", choices=ev.ARQUITECTURAS)
    ap.add_argument(
        "--metodo",
        default="function_calling",
        choices=ev.METODOS,
        help="método de salida estructurada del LLM",
    )
    ap.add_argument(
        "--juez", default=None, help="id de OpenRouter del juez (por omisión LLM_MODEL_MAYOR)"
    )
    ap.add_argument(
        "--sin-juez", action="store_true", help="no califica el mensaje con el juez LLM"
    )
    ap.add_argument(
        "--repeticiones", type=int, default=1, help="corridas idénticas para medir variabilidad"
    )
    ap.add_argument("--ids", nargs="*", default=None, help="solo estos casos (depuración)")
    ap.add_argument("--workers", type=int, default=8, help="casos en paralelo")
    ap.add_argument("--experimento", default="novapedidos-evaluacion")
    ap.add_argument("--tracking-uri", default=None)
    ap.add_argument("--salida", default=None, help="JSON de resumen (por omisión eval/resultados/)")
    args = ap.parse_args()
    try:
        evaluar(args)
    except FileNotFoundError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
