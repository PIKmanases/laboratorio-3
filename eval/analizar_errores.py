"""Analiza los casos fallidos de una corrida MIRANDO SU TRAZA, antes de cambiar nada.

La lógica determinista (reglas, resolución, fechas) ya está probada con pruebas unitarias, así que
un fallo casi siempre nace en la interpretación del LLM, en la resolución de productos o en el caso
mismo. Para cada caso con `pedido_exacto` falso muestra: el mensaje, las diferencias con el
esperado, lo que EXTRAJO el LLM (span `extraer` de la traza), los tags de la traza y una primera
clasificación (categoría y origen probable) que luego se confirma leyendo la evidencia.

Uso:  .venv/bin/python eval/analizar_errores.py --dataset propios --run RUN_ID [--run OTRO_ID ...]
      .venv/bin/python eval/analizar_errores.py --dataset propios --grupo 20261201-101500
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

import mlflow  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

load_dotenv(RAIZ / ".env")

from novapedidos import evaluacion_mlflow as ev  # noqa: E402
from novapedidos.trazas import mlflow_disponible  # noqa: E402

LOCAL = RAIZ / "eval" / ".mlflow" / "mlflow.db"


def _valor(trace, nombre: str):
    for a in trace.info.assessments or []:
        if a.name == nombre:
            return a.value if hasattr(a, "value") else None
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", required=True, choices=list(ev.DATASETS))
    ap.add_argument("--run", action="append", default=[], help="run_id (repetible)")
    ap.add_argument(
        "--grupo", default=None, help="tag `grupo` de evaluar.py: usa todas sus repeticiones"
    )
    ap.add_argument("--experimento", default="novapedidos-evaluacion")
    ap.add_argument("--tracking-uri", default=None)
    ap.add_argument("--salida", default=None, help="guarda el informe en Markdown")
    args = ap.parse_args()

    uri = args.tracking_uri or os.environ.get("MLFLOW_TRACKING_URI")
    # mismo criterio que evaluar.py: el servidor si responde; si no, el almacén local
    mlflow.set_tracking_uri(uri if uri and mlflow_disponible(uri) else f"sqlite:///{LOCAL}")
    exp = mlflow.get_experiment_by_name(args.experimento)
    if exp is None:
        print(f"No existe el experimento {args.experimento!r}", file=sys.stderr)
        return 2
    runs = list(args.run)
    if args.grupo:
        df = mlflow.search_runs(
            experiment_ids=[exp.experiment_id],
            filter_string=f"tags.grupo = '{args.grupo}' and tags.tipo_corrida = 'evaluacion'",
        )
        runs += df["run_id"].tolist()
    if not runs:
        print("Indica --run o --grupo", file=sys.stderr)
        return 2

    casos = {c["id"]: c for c in ev.cargar_casos(args.dataset)}
    fallos: dict[str, list[dict]] = {}
    for run_id in runs:
        for t in mlflow.search_traces(
            locations=[exp.experiment_id], run_id=run_id, return_type="list"
        ):
            if _valor(t, "pedido_exacto") is True:
                continue
            cid = t.info.client_request_id
            raiz = next(s for s in t.data.spans if s.parent_id is None)
            obtenido = (raiz.outputs or {}).get("respuesta") or {}
            ops, uso = ev.operaciones_de_traza(t)
            caso = casos[cid]
            categoria, origen, pista = ev.clasificar_fallo(
                caso["esperado"],
                obtenido,
                ops,
                (t.info.tags or {}).get("extraccion_fallida") == "true",
            )
            fallos.setdefault(cid, []).append(
                {
                    "run": run_id,
                    "obtenido": obtenido,
                    "ops": ops,
                    "categoria": categoria,
                    "origen": origen,
                    "pista": pista,
                    "tags": t.info.tags or {},
                }
            )

    lineas = [f"# Análisis de errores · {args.dataset} · {len(runs)} corrida(s)\n"]
    lineas.append(f"Casos con algún fallo: **{len(fallos)}** de {len(casos)}\n")
    for cid, items in sorted(fallos.items()):
        caso, primero = casos[cid], items[0]
        lineas.append(f"## {cid} · {caso['tipo']} · falla en {len(items)}/{len(runs)} corrida(s)")
        lineas.append(f"- Mensaje: `{json.dumps(caso['entrada']['mensajes'], ensure_ascii=False)}`")
        for k, (ok, expl) in ev.comparar(primero["obtenido"], caso["esperado"]).items():
            if not ok:
                lineas.append(f"- Difiere en **{k}**: {expl}")
        lineas.append("- Lo que extrajo el LLM (span `extraer`):")
        for op in primero["ops"]:
            lineas.append(
                f"  - {op['accion']} · «{op['producto']}» · candidatos={op['candidatos']} · "
                f"cantidad={op['cantidad']} · unidad={op['unidad']}"
            )
        lineas.append(
            f"- Clasificación inicial: **{primero['categoria']}**, "
            f"origen probable **{primero['origen']}**"
        )
        lineas.append(f"- Pista: {primero['pista']}\n")
    resumen = Counter((v[0]["categoria"], v[0]["origen"]) for v in fallos.values())
    lineas.append("## Resumen")
    for (categoria, origen), n in resumen.most_common():
        lineas.append(f"- {categoria} (origen {origen}): {n}")
    texto = "\n".join(lineas) + "\n"
    print(texto)
    if args.salida:
        Path(args.salida).write_text(texto, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
