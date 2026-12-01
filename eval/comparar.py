# ruff: noqa: E501  (tablas de informe en una línea por fila)
"""Compara configuraciones (modelo / método de salida estructurada) en calidad, latencia y costo.

Aplica LITERALMENTE la regla de `evidencia/criterio_decision.md`, escrita antes de correr nada.

Uso:
    .venv/bin/python eval/comparar.py                       # corre todo y analiza (cuesta dinero)
    .venv/bin/python eval/comparar.py --solo-analisis       # re-analiza las corridas ya guardadas
    .venv/bin/python eval/comparar.py --solo ling-fc nemo-fc --ids D001 D002 --repeticiones 1   # humo

Condiciones iguales: mismo código, mismos conjuntos y prompt, temperatura 0, mismos casos en paralelo,
sin juez, 3 repeticiones intercaladas (el orden de las configuraciones se invierte en las rondas
pares). Cada corrida queda en `evidencia/corridas/` y, además, como corrida de MLflow.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from argparse import Namespace
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(RAIZ / "src"))

import evaluar  # noqa: E402

from novapedidos import evaluacion_mlflow as ev  # noqa: E402
from novapedidos.precios import consultar_precio  # noqa: E402

EVIDENCIA = RAIZ / "evidencia"
CORRIDAS = EVIDENCIA / "corridas"
DATASETS = ("dev", "propios")

# (id, modelo, método de salida estructurada). La primera es la base; cada otra cambia UN factor.
CONFIGS = [
    ("ling-fc", "inclusionai/ling-3.0-flash", "function_calling"),  # base
    ("deepseek-fc", "deepseek/deepseek-v4.1-flash-1017", "function_calling"),  # factor: modelo
    ("nemo-fc", "mistralai/mistral-nemo", "function_calling"),  # factor: modelo
    ("glm-fc", "z-ai/glm-5.3-flash", "function_calling"),  # factor: modelo
    ("haiku-fc", "anthropic/claude-haiku-5.5", "function_calling"),  # factor: modelo
    ("ling-json", "inclusionai/ling-3.0-flash", "json_schema"),  # factor: método
]
BASE = "ling-fc"

# Regla de decisión (evidencia/criterio_decision.md §5)
PUERTAS = {
    "extraccion_valida_min": 0.99,
    "confirmacion_erronea_max": 0.01,
    "sin_datos_inventados_min": 0.97,
    "p95_max_s": 20.0,
}
BANDA_EQUIVALENCIA = 0.02  # 2.0 puntos de pedido_exacto
AHORRO_MINIMO = 0.20  # 20 % de costo para reemplazar la base
BOOTSTRAP = 10_000


def _bool(v) -> bool:
    return v is True or str(v).lower() in ("yes", "true", "1", "1.0")


# --------------------------------------------------------------------------- ejecución


def archivo(config_id: str, dataset: str, ronda: int) -> Path:
    return CORRIDAS / f"{config_id}__{dataset}__r{ronda}.json"


def ejecutar(args) -> None:
    CORRIDAS.mkdir(parents=True, exist_ok=True)
    configs = [c for c in CONFIGS if not args.solo or c[0] in args.solo]
    guardar_precios(configs)
    for ronda in range(1, args.repeticiones + 1):
        orden = configs if ronda % 2 else configs[::-1]  # intercalado: se invierte en rondas pares
        for config_id, modelo, metodo in orden:
            for dataset in DATASETS:
                if args.ids and not {c["id"] for c in ev.cargar_casos(dataset)} & set(args.ids):
                    continue  # humo: ese conjunto no tiene ninguno de los ids pedidos
                destino = archivo(config_id, dataset, ronda)
                if destino.exists() and not args.ids:
                    print(f"(ya existe {destino.name})")
                    continue
                print(
                    f"\n##### ronda {ronda} · {config_id} · {dataset} · {datetime.now():%H:%M:%S}"
                )
                evaluar.evaluar(
                    Namespace(
                        dataset=dataset,
                        modelo=modelo,
                        prompt="v1",
                        arquitectura="extraccion_reglas",
                        metodo=metodo,
                        juez=None,
                        sin_juez=True,
                        repeticiones=1,
                        ids=args.ids,
                        workers=args.workers,
                        experimento="novapedidos-comparacion",
                        tracking_uri=None,
                        salida=str(destino) if not args.ids else str(EVIDENCIA / "humo.json"),
                    )
                )


def guardar_precios(configs) -> None:
    """Precio publicado el día de la corrida (para poder recalcular el costo)."""
    precios = {}
    for _id, modelo, _ in configs:
        p = consultar_precio(modelo, "https://openrouter.ai/api/v1")
        if p is None:
            raise SystemExit(f"No se pudo obtener el precio de {modelo}; no se compara sin costo")
        precios[modelo] = {
            "usd_por_millon_entrada": float(p.entrada) * 1e6,
            "usd_por_millon_salida": float(p.salida) * 1e6,
        }
    (EVIDENCIA / "precios.json").write_text(
        json.dumps(
            {
                "fecha": datetime.now().isoformat(timespec="seconds"),
                "fuente": "OpenRouter GET /models",
                "modelos": precios,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


# --------------------------------------------------------------------------- análisis


def percentil(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    i, f = int(k), k - int(k)
    return xs[i] if i + 1 >= len(xs) else xs[i] * (1 - f) + xs[i + 1] * f


def cargar_llamadas(max_rondas: int = 99) -> dict[str, list[dict]]:
    """config_id -> una fila por (caso, ronda) con todo lo medido."""
    esperado = {(d, c["id"]): c["esperado"]["estado"] for d in DATASETS for c in ev.cargar_casos(d)}
    llamadas: dict[str, list[dict]] = {}
    for config_id, _, _ in CONFIGS:
        for dataset in DATASETS:
            for ronda in range(1, max_rondas + 1):
                f = archivo(config_id, dataset, ronda)
                if not f.exists():
                    break
                filas = json.loads(f.read_text())["filas_por_repeticion"][0]
                for caso, v in filas.items():
                    obtenido = v.get("estado_obtenido")
                    llamadas.setdefault(config_id, []).append(
                        {
                            "dataset": dataset,
                            "caso": caso,
                            "ronda": ronda,
                            "exacto": _bool(v.get("pedido_exacto")),
                            "extraccion_valida": _bool(v.get("extraccion_valida")),
                            "sin_inventar": _bool(v.get("sin_datos_inventados")),
                            "confirmacion_erronea": obtenido == "confirmado"
                            and esperado[(dataset, caso)] != "confirmado",
                            "latencia": float(v.get("latencia_s") or 0),
                            "latencia_llm": float(v.get("latencia_llm_s") or 0),
                            "costo": float(v.get("costo_usd") or 0),
                            "tokens": int(v.get("tokens_total") or 0),
                        }
                    )
    return llamadas


def resumir(filas: list[dict]) -> dict:
    n = len(filas)
    rondas = sorted({f["ronda"] for f in filas})
    por_ronda = [statistics.mean(f["exacto"] for f in filas if f["ronda"] == r) for r in rondas]
    exactos = sum(f["exacto"] for f in filas)
    costo = statistics.mean(f["costo"] for f in filas)
    por_dataset = {
        d: statistics.mean(f["exacto"] for f in filas if f["dataset"] == d) for d in DATASETS
    }
    return {
        "llamadas": n,
        "pedido_exacto": exactos / n,
        "pedido_exacto_por_ronda": por_ronda,
        "pedido_exacto_desv_rondas": statistics.stdev(por_ronda) if len(por_ronda) > 1 else 0.0,
        "pedido_exacto_por_conjunto": por_dataset,
        "extraccion_valida": statistics.mean(f["extraccion_valida"] for f in filas),
        "sin_datos_inventados": statistics.mean(f["sin_inventar"] for f in filas),
        "confirmacion_erronea": statistics.mean(f["confirmacion_erronea"] for f in filas),
        "latencia_p50_s": percentil([f["latencia"] for f in filas], 0.5),
        "latencia_p95_s": percentil([f["latencia"] for f in filas], 0.95),
        "latencia_llm_p50_s": percentil([f["latencia_llm"] for f in filas], 0.5),
        "latencia_llm_p95_s": percentil([f["latencia_llm"] for f in filas], 0.95),
        "tokens_promedio": statistics.mean(f["tokens"] for f in filas),
        "costo_por_solicitud_usd": costo,
        "costo_por_1000_usd": costo * 1000,
        "costo_por_pedido_correcto_usd": (costo * n) / exactos if exactos else float("inf"),
    }


def diferencia_bootstrap(a: list[dict], base: list[dict]) -> dict:
    """Diferencia de pedido_exacto (a - base) por caso (promedio de rondas), IC 95 % por bootstrap."""

    def por_caso(filas):
        acc: dict[tuple, list[bool]] = {}
        for f in filas:
            acc.setdefault((f["dataset"], f["caso"]), []).append(f["exacto"])
        return {k: statistics.mean(v) for k, v in acc.items()}

    pa, pb = por_caso(a), por_caso(base)
    claves = sorted(set(pa) & set(pb))
    d = [pa[k] - pb[k] for k in claves]
    rng = random.Random(0)
    medias = sorted(statistics.mean(rng.choices(d, k=len(d))) for _ in range(BOOTSTRAP))
    return {
        "diferencia": statistics.mean(d),
        "ic95": [medias[int(0.025 * BOOTSTRAP)], medias[int(0.975 * BOOTSTRAP)]],
        "casos": len(d),
    }


def decidir(res: dict[str, dict], dif: dict[str, dict]) -> dict:
    """Regla de evidencia/criterio_decision.md §5, paso a paso (devuelve también el porqué)."""
    pasos = []
    puertas = {}
    for c, r in res.items():
        fallas = []
        if r["extraccion_valida"] < PUERTAS["extraccion_valida_min"]:
            fallas.append(
                f"extraccion_valida {r['extraccion_valida']:.3f} < {PUERTAS['extraccion_valida_min']}"
            )
        if r["confirmacion_erronea"] > PUERTAS["confirmacion_erronea_max"]:
            fallas.append(f"confirmacion_erronea {r['confirmacion_erronea']:.3%} > 1.0%")
        if r["sin_datos_inventados"] < PUERTAS["sin_datos_inventados_min"]:
            fallas.append(f"sin_datos_inventados {r['sin_datos_inventados']:.3f} < 0.97")
        if r["latencia_p95_s"] > PUERTAS["p95_max_s"]:
            fallas.append(f"latencia p95 {r['latencia_p95_s']:.1f} s > 20 s")
        puertas[c] = fallas
    pasan = [c for c in res if not puertas[c]]
    pasos.append(f"1. Puertas: pasan {pasan}; no pasan { {c: f for c, f in puertas.items() if f} }")
    if not pasan:
        return {"ganador": None, "pasos": pasos, "puertas": puertas}
    mejor = max(res[c]["pedido_exacto"] for c in pasan)
    equivalentes = [c for c in pasan if res[c]["pedido_exacto"] >= mejor - BANDA_EQUIVALENCIA]
    pasos.append(
        f"2. Equivalencia: mejor pedido_exacto = {mejor:.3f}; "
        f"equivalentes a la mejor (≤ 2.0 puntos) = {equivalentes}"
    )

    def mas_barata(candidatas: list[str]) -> str:
        barato = min(res[c]["costo_por_solicitud_usd"] for c in candidatas)
        cercanas = [c for c in candidatas if res[c]["costo_por_solicitud_usd"] <= barato * 1.2]
        return min(
            cercanas, key=lambda c: res[c]["latencia_p95_s"]
        )  # a ≤ 20 % de costo, la más rápida

    if BASE not in pasan:
        ganador = mas_barata(equivalentes)
        pasos.append(
            f"3. La base no pasa las puertas: gana la más barata de las equivalentes: {ganador}"
        )
        return {
            "ganador": ganador,
            "pasos": pasos,
            "puertas": puertas,
            "equivalentes": equivalentes,
        }

    # 4. No se cambia la base por poco: un reemplazo exige (a) ahorrar >= 20 % sin ser peor que la base
    # por más de la banda, o (b) mejorar con un IC 95 % que excluya 0.
    adoptables, detalle = [], []
    for c in equivalentes:
        if c == BASE:
            continue
        ahorro = 1 - res[c]["costo_por_solicitud_usd"] / res[BASE]["costo_por_solicitud_usd"]
        no_peor = res[c]["pedido_exacto"] >= res[BASE]["pedido_exacto"] - BANDA_EQUIVALENCIA
        a = ahorro >= AHORRO_MINIMO and no_peor
        b = dif[c]["ic95"][0] > 0
        detalle.append((c, f"ahorro {ahorro:.0%}", f"(a) {a}", f"(b) mejora real {b}"))
        if a or b:
            adoptables.append(c)
    pasos.append(
        "3-4. La base pasa las puertas; un reemplazo equivalente a la mejor exige ahorrar ≥ 20 % del "
        f"costo sin ser peor que la base por más de 2 puntos (a), o mejorar con IC 95 % que excluya 0 (b). "
        f"Evaluadas: {detalle or 'ninguna'}. Adoptables: {adoptables or 'ninguna'}"
    )
    if not adoptables:
        return {"ganador": BASE, "pasos": pasos, "puertas": puertas, "equivalentes": equivalentes}
    ganador = mas_barata(adoptables)
    pasos.append(
        f"   Entre las adoptables, la más barata (a ≤ 20 % de ella, la de menor p95): {ganador}"
    )
    return {"ganador": ganador, "pasos": pasos, "puertas": puertas, "equivalentes": equivalentes}


def analizar(max_rondas: int = 99) -> None:
    sufijo = "" if max_rondas == 99 else f"_{max_rondas}rondas"
    llamadas = cargar_llamadas(max_rondas)
    if BASE not in llamadas:
        raise SystemExit("No hay corridas de la base en evidencia/corridas/")
    res = {c: resumir(f) for c, f in llamadas.items()}
    for c, r in res.items():
        if r["costo_por_solicitud_usd"] <= 0:
            raise SystemExit(f"{c}: costo 0, falta el precio del modelo; no se puede comparar")
    dif = {c: diferencia_bootstrap(llamadas[c], llamadas[BASE]) for c in res if c != BASE}
    decision = decidir(res, dif)
    precios = json.loads((EVIDENCIA / "precios.json").read_text())["modelos"]
    salida = {
        "generado": datetime.now().isoformat(timespec="seconds"),
        "criterio": "evidencia/criterio_decision.md",
        "configuraciones": {c: {"modelo": m, "metodo": me} for c, m, me in CONFIGS if c in res},
        "precios": precios,
        "resultados": res,
        "diferencia_vs_base": dif,
        "decision": decision,
    }
    (EVIDENCIA / f"resultados{sufijo}.json").write_text(
        json.dumps(salida, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (EVIDENCIA / f"resumen{sufijo}.md").write_text(informe(salida), encoding="utf-8")
    print(informe(salida))


def informe(s: dict) -> str:
    res, dif, dec = s["resultados"], s["diferencia_vs_base"], s["decision"]
    L = [
        "# Comparación de configuraciones (calidad, latencia, costo)\n",
        f"Generado {s['generado']} · regla: `{s['criterio']}` · "
        f"{next(iter(res.values()))['llamadas']} llamadas por configuración (152 casos x rondas)\n",
        "## Calidad\n",
        "| Configuración | pedido_exacto | desv. entre rondas | dev | propios | Δ vs base [IC 95 %] | extracción válida | sin inventar | confirmación errónea |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for c, r in res.items():
        d = dif.get(c)
        delta = (
            "—"
            if d is None
            else f"{d['diferencia'] * 100:+.1f} pts [{d['ic95'][0] * 100:+.1f}, {d['ic95'][1] * 100:+.1f}]"
        )
        L.append(
            f"| {c} | {r['pedido_exacto']:.3f} | {r['pedido_exacto_desv_rondas']:.3f} | "
            f"{r['pedido_exacto_por_conjunto']['dev']:.3f} | {r['pedido_exacto_por_conjunto']['propios']:.3f} | {delta} | "
            f"{r['extraccion_valida']:.3f} | {r['sin_datos_inventados']:.3f} | {r['confirmacion_erronea']:.2%} |"
        )
    L += [
        "\n## Latencia (por solicitud, de punta a punta)\n",
        "| Configuración | p50 (s) | p95 (s) | solo LLM p50 (s) | solo LLM p95 (s) |",
        "|---|---|---|---|---|",
    ]
    for c, r in res.items():
        L.append(
            f"| {c} | {r['latencia_p50_s']:.2f} | {r['latencia_p95_s']:.2f} | {r['latencia_llm_p50_s']:.2f} | {r['latencia_llm_p95_s']:.2f} |"
        )
    L += [
        "\n## Costo\n",
        "| Configuración | USD/M entrada | USD/M salida | tokens/solicitud | USD por solicitud | USD por 1 000 | USD por pedido correcto |",
        "|---|---|---|---|---|---|---|",
    ]
    for c, r in res.items():
        p = s["precios"][s["configuraciones"][c]["modelo"]]
        L.append(
            f"| {c} | {p['usd_por_millon_entrada']:.3f} | {p['usd_por_millon_salida']:.3f} | {r['tokens_promedio']:.0f} | "
            f"{r['costo_por_solicitud_usd']:.6f} | {r['costo_por_1000_usd']:.3f} | {r['costo_por_pedido_correcto_usd']:.6f} |"
        )
    L += [
        "\n## Decisión (regla aplicada paso a paso)\n",
        *[f"- {p}" for p in dec["pasos"]],
        f"\n**Ganador: `{dec['ganador']}`**\n",
    ]
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--repeticiones", type=int, default=3)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--solo", nargs="*", default=None, help="solo estas configuraciones (humo)")
    ap.add_argument("--ids", nargs="*", default=None, help="solo estos casos (humo)")
    ap.add_argument("--solo-analisis", action="store_true")
    ap.add_argument("--rondas", type=int, default=99, help="analizar solo las primeras N rondas")
    args = ap.parse_args()
    if not args.solo_analisis:
        ejecutar(args)
    if not args.ids:
        analizar(args.rondas)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
