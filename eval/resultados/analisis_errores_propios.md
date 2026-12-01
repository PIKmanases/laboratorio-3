# Análisis de errores · propios · 3 corrida(s)

Casos con algún fallo: **7** de 68

## E019 · unidades · falla en 2/3 corrida(s)
- Mensaje: `["Buenas, una docena de kola de litro y medio y un quintal de arroz la ceiba"]`
- Difiere en **estado**: obtuvo requiere_revision, esperaba confirmado
- Difiere en **lineas**: obtuvo {'B02': 1}, esperaba {'A02': 1, 'B02': 1}
- Difiere en **total**: obtuvo 144.0, esperaba 624.0
- Difiere en **pendientes**: obtuvo [('producto_ambiguo', ('A01', 'A02'))], esperaba []
- Difiere en **motivos**: obtuvo ['producto_ambiguo'], esperaba []
- Lo que extrajo el LLM (span `extraer`):
  - agregar · «kola de litro y medio» · candidatos=['B02'] · cantidad=1 · unidad=docenas
  - agregar · «arroz la ceiba» · candidatos=['A02'] · cantidad=1 · unidad=venta
- Clasificación inicial: **falso_ambiguo**, origen probable **resolucion**
- Pista: marcó ambiguo ['A01', 'A02']; el esperado entrega ['A02', 'B02']; candidatos del LLM: [['B02'], ['A02']]

## E020 · descuento · falla en 1/3 corrida(s)
- Mensaje: `["Hola, me manda 5 quintales de arroz la ceiba"]`
- Difiere en **estado**: obtuvo requiere_revision, esperaba confirmado
- Difiere en **lineas**: obtuvo {}, esperaba {'A02': 5}
- Difiere en **total**: obtuvo 0.0, esperaba 2352.0
- Difiere en **pendientes**: obtuvo [('producto_ambiguo', ('A01', 'A02'))], esperaba []
- Difiere en **motivos**: obtuvo ['producto_ambiguo'], esperaba []
- Lo que extrajo el LLM (span `extraer`):
  - agregar · «arroz la ceiba» · candidatos=['A02'] · cantidad=5 · unidad=venta
- Clasificación inicial: **falso_ambiguo**, origen probable **resolucion**
- Pista: marcó ambiguo ['A01', 'A02']; el esperado entrega ['A02']; candidatos del LLM: [['A02']]

## E025 · correccion · falla en 2/3 corrida(s)
- Mensaje: `["Necesito 2 de detergente espumoso, 3 de cloro y 1 de papel suave de 4. Mejor sin el cloro"]`
- Difiere en **estado**: obtuvo requiere_revision, esperaba confirmado
- Difiere en **lineas**: obtuvo {'L01': 2}, esperaba {'L01': 2, 'L04': 1}
- Difiere en **total**: obtuvo 528.0, esperaba 744.0
- Difiere en **pendientes**: obtuvo [('producto_ambiguo', ('L04', 'L05'))], esperaba []
- Difiere en **motivos**: obtuvo ['producto_ambiguo'], esperaba []
- Lo que extrajo el LLM (span `extraer`):
  - agregar · «detergente espumoso» · candidatos=['L01'] · cantidad=2 · unidad=venta
  - agregar · «cloro» · candidatos=['L03'] · cantidad=3 · unidad=venta
  - agregar · «papel suave» · candidatos=['L04'] · cantidad=1 · unidad=venta
  - quitar · «cloro» · candidatos=['L03'] · cantidad=None · unidad=venta
- Clasificación inicial: **falso_ambiguo**, origen probable **resolucion**
- Pista: marcó ambiguo ['L04', 'L05']; el esperado entrega ['L01', 'L04']; candidatos del LLM: [['L01'], ['L03'], ['L04'], ['L03']]

## E042 · simple · falla en 3/3 corrida(s)
- Mensaje: `["Hola, 3 cocas de litro y medio y 2 cocas de 600"]`
- Difiere en **estado**: obtuvo requiere_revision, esperaba confirmado
- Difiere en **lineas**: obtuvo {}, esperaba {'B01': 2, 'B02': 3}
- Difiere en **total**: obtuvo 0.0, esperaba 672.0
- Difiere en **pendientes**: obtuvo [('producto_ambiguo', ('B01', 'B02', 'B03')), ('producto_ambiguo', ('B01', 'B02', 'B03'))], esperaba []
- Difiere en **motivos**: obtuvo ['producto_ambiguo'], esperaba []
- Lo que extrajo el LLM (span `extraer`):
  - agregar · «coca» · candidatos=['B02'] · cantidad=3 · unidad=venta
  - agregar · «coca» · candidatos=['B01'] · cantidad=2 · unidad=venta
- Clasificación inicial: **falso_ambiguo**, origen probable **resolucion**
- Pista: marcó ambiguo ['B01', 'B02', 'B03']; el esperado entrega ['B01', 'B02']; candidatos del LLM: [['B02'], ['B01']]

## E055 · audio · falla en 3/3 corrida(s)
- Mensaje: `["(audio transcrito) eh buenas tardes este quería pedirle dos fardos de agua cristal de litro y medio y este... tres cajas de cloro, no perdón, cuatro, y pues una de manías"]`
- Difiere en **lineas**: obtuvo {'B08': 2, 'L03': 4, 'S04': 1}, esperaba {'B08': 2, 'L03': 4, 'S06': 1}
- Difiere en **total**: obtuvo 626.0, esperaba 636.0
- Lo que extrajo el LLM (span `extraer`):
  - agregar · «agua cristal 1.5 L» · candidatos=['B08'] · cantidad=2 · unidad=venta
  - agregar · «cloro blancura» · candidatos=['L03'] · cantidad=3 · unidad=venta
  - corregir · «cloro blancura» · candidatos=['L03'] · cantidad=4 · unidad=venta
  - agregar · «chicharritos» · candidatos=['S04'] · cantidad=1 · unidad=venta
- Clasificación inicial: **producto_equivocado**, origen probable **LLM**
- Pista: faltan ['S06'], sobran ['S04']; candidatos LLM ['B08', 'L03', 'S04']

## E056 · varios_mensajes · falla en 1/3 corrida(s)
- Mensaje: `["Buenas", "mándeme 3 de detergente espumoso y 2 de papel suave de 4 rollos", "ah y agregue 2 de detergente más", "no, mejor el papel que sean 5"]`
- Difiere en **estado**: obtuvo requiere_revision, esperaba confirmado
- Difiere en **lineas**: obtuvo {'L01': 5}, esperaba {'L01': 5, 'L04': 5}
- Difiere en **total**: obtuvo 1320.0, esperaba 2400.0
- Difiere en **pendientes**: obtuvo [('producto_ambiguo', ('L04', 'L05')), ('producto_ambiguo', ('L04', 'L05'))], esperaba []
- Difiere en **motivos**: obtuvo ['producto_ambiguo'], esperaba []
- Lo que extrajo el LLM (span `extraer`):
  - agregar · «detergente espumoso» · candidatos=['L01'] · cantidad=3 · unidad=venta
  - agregar · «papel suave» · candidatos=['L04'] · cantidad=2 · unidad=venta
  - agregar · «detergente espumoso» · candidatos=['L01'] · cantidad=2 · unidad=venta
  - corregir · «papel suave» · candidatos=['L04'] · cantidad=5 · unidad=venta
- Clasificación inicial: **falso_ambiguo**, origen probable **resolucion**
- Pista: marcó ambiguo ['L04', 'L05']; el esperado entrega ['L01', 'L04']; candidatos del LLM: [['L01'], ['L04'], ['L01'], ['L04']]

## E059 · interpretacion · falla en 1/3 corrida(s)
- Mensaje: `["necesito 2 de kola 600", "no, mejor sin la kola, ya no la necesito"]`
- Difiere en **estado**: obtuvo requiere_revision, esperaba fuera_de_alcance
- Difiere en **fecha**: obtuvo 2026-12-18, esperaba None
- Difiere en **pendientes**: obtuvo [('producto_ambiguo', ('B01', 'B02', 'B03'))], esperaba []
- Difiere en **motivos**: obtuvo ['producto_ambiguo'], esperaba []
- Lo que extrajo el LLM (span `extraer`):
  - agregar · «kola» · candidatos=['B01'] · cantidad=2 · unidad=venta
  - quitar · «kola» · candidatos=['B01'] · cantidad=None · unidad=venta
- Clasificación inicial: **falso_ambiguo**, origen probable **resolucion**
- Pista: marcó ambiguo ['B01', 'B02', 'B03']; el esperado entrega []; candidatos del LLM: [['B01'], ['B01']]

## Resumen
- falso_ambiguo (origen resolucion): 6
- producto_equivocado (origen LLM): 1
