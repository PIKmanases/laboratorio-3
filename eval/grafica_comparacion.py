"""Gráfica de la comparación: costo vs calidad (p95 en la etiqueta). Lee resultados.json."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

RAIZ = Path(__file__).resolve().parents[1]
datos = json.loads((RAIZ / "evidencia" / "resultados.json").read_text())
res, ganador = datos["resultados"], datos["decision"]["ganador"]

DESPLAZAMIENTO = {"ling-json": (-14, -46), "ling-fc": (22, -34), "deepseek-fc": (14, -4)}
fig, ax = plt.subplots(figsize=(7.5, 4.6), dpi=150)
for c, r in res.items():
    x, y = r["costo_por_1000_usd"], r["pedido_exacto"] * 100
    es_ganador = c == ganador
    ax.scatter(x, y, s=70, color="#1f6f8b" if es_ganador else "#8a8f98", zorder=3)
    ax.annotate(
        f"{c}\np95 {r['latencia_p95_s']:.1f} s",
        (x, y),
        textcoords="offset points",
        xytext=DESPLAZAMIENTO.get(c, (7, 6)),
        fontsize=8,
        color="#1f6f8b" if es_ganador else "#444",
    )
ax.axhspan(
    max(r["pedido_exacto"] for r in res.values()) * 100 - 2,
    max(r["pedido_exacto"] for r in res.values()) * 100 + 0.5,
    color="#1f6f8b",
    alpha=0.08,
    zorder=1,
)
ax.text(
    0.99,
    0.97,
    "banda de equivalencia (≤ 2 puntos de la mejor)",
    transform=ax.transAxes,
    ha="right",
    va="top",
    fontsize=8,
    color="#1f6f8b",
)
ax.set_xlabel("Costo por 1 000 solicitudes (USD)")
ax.set_ylabel("pedido_exacto (%) · dev + propios")
ax.set_title("Costo vs calidad por configuración (ganador en azul)", fontsize=10, loc="left")
for lado in ("top", "right"):
    ax.spines[lado].set_visible(False)
ax.grid(color="#e5e7eb", linewidth=0.6, zorder=0)
fig.tight_layout()
fig.savefig(RAIZ / "evidencia" / "costo_vs_calidad.png")
print("evidencia/costo_vs_calidad.png")
