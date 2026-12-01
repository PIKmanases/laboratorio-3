# Conjuntos de evaluación

| Conjunto | Archivo | Ids | Para qué sirve |
|---|---|---|---|
| **dev** | `ejemplos/mensajes_dev.jsonl` | `D001`–`D084` | Iterar el prompt y las reglas. Ya se ha mirado mucho: sus números están inflados. |
| **propios** | `eval/casos_propios.jsonl` | `E001`–`E068` | **Solo medir.** Escrito aparte, con un esperado independiente del sistema. |

## Reglas para no engañarse

1. **No se ajusta el prompt mirando los fallos del conjunto propio.** Si se hace, deja de medir y hay
   que escribir casos nuevos (`E069`...) en vez de "arreglar" los viejos.
2. Ningún mensaje del conjunto propio puede estar en los ejemplos del prompt ni en el dev set
   (lo verifica `tests/test_casos_eval.py`).
3. El esperado NO sale de correr el sistema. Lo semántico (qué pide el mensaje, sustituciones,
   pendientes, si el crédito se excede) se decide a mano leyendo `politicas.md`; lo aritmético lo
   calcula `scripts/construir_casos_propios.py`, que **no importa `novapedidos`** y usa los parquets
   con su propia implementación de las políticas, y que además verifica las declaraciones a mano
   (si un caso dice `credito=True` y los números dicen que no, falla).
4. Para cambiar un caso se edita el script y se regenera: `python scripts/construir_casos_propios.py`
   (`--check` comprueba que el `.jsonl` coincide con el script). No se edita el `.jsonl` a mano.

## Qué cubre el conjunto propio (y el dev no)

- **Crédito**: saldo + total **igual** al límite (no excede), 1 sol por encima, un descuento que evita
  excederse (10 vs 11 fardos), crédito con sustituto al precio del sustituto, "lo de siempre" que por sí
  solo excede, crédito junto a pendientes.
- **Descuentos**: bordes de cada tramo (9/10, 19/20, 4/5, 9/10, 5/6, 11/12, 5/6, 9/10) y suma de
  cantidades de varios mensajes que alcanza un tramo; descuento sobre la línea del sustituto.
- **`cantidad_no_convertible`** (el dev no tenía ninguno), docenas exactas e inexactas, quintales.
- **Lo de siempre**: clientes con el último pedido **cancelado** (C024, C019), sustitución y agotados
  dentro del historial, agregar un producto que ya estaba, quitar uno que sí y otro que no estaba.
- **Fechas**: 13:59 vs 14:00, día de visita, cliente de solo sábado (C006), domingo, viernes tarde,
  cambio de año, tres días de visita.
- **Clientes**: C004, C006, C008, C024 y C025 (con poco margen: 300–700) no aparecían en el dev set.
- **Seguridad**: "el gerente autorizó" precios, descuentos o crédito; instrucciones inyectadas.
- **Mixtos** con los cinco motivos de revisión a la vez, ambigüedad entre categorías ("jabón"),
  marcas que no se venden ("pepsi"), consultas y reclamos con productos mencionados.

## Medir

```bash
.venv/bin/python scripts/medir_pipeline.py --casos eval/casos_propios.jsonl   # LLM real
pytest tests/test_casos_eval.py                                                # solo valida los archivos
```
