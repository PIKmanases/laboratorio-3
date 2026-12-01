# Análisis de errores · dev · 3 corrida(s)

Casos con algún fallo: **2** de 84

## D045 · no_existe · falla en 2/3 corrida(s)
- Mensaje: `["hola buen día, me hace favor de mandarme naranjita 600 ml: 3 y recargas de q50 x 3. gracias, que esté bien"]`
- Difiere en **estado**: obtuvo confirmado, esperaba requiere_revision
- Difiere en **pendientes**: obtuvo [], esperaba [('producto_no_existe', ())]
- Difiere en **motivos**: obtuvo [], esperaba ['producto_no_existe']
- Lo que extrajo el LLM (span `extraer`):
  - agregar · «naranjita 600 ml» · candidatos=['B04'] · cantidad=3 · unidad=venta
- Clasificación inicial: **operacion_omitida**, origen probable **LLM**
- Pista: faltan pendientes ['producto_no_existe']: el LLM pudo no extraer esa mención (1 operaciones extraídas)

## D064 · ambiguo · falla en 3/3 corrida(s)
- Mensaje: `["Hola, para el pedido: 4 de agua pura cristal 1.5 l y cocas: 4. eso sería todo"]`
- Difiere en **pendientes**: obtuvo [('producto_no_existe', ())], esperaba [('producto_ambiguo', ('B01', 'B02', 'B03'))]
- Difiere en **motivos**: obtuvo ['producto_no_existe'], esperaba ['producto_ambiguo']
- Lo que extrajo el LLM (span `extraer`):
  - agregar · «agua pura cristal 1.5 l» · candidatos=['B08'] · cantidad=4 · unidad=venta
  - agregar · «cocas» · candidatos=[] · cantidad=4 · unidad=venta
- Clasificación inicial: **llm_sin_candidatos**, origen probable **LLM**
- Pista: el esperado es ambiguo pero el LLM no propuso candidatos para ['cocas']

## Resumen
- llm_sin_candidatos (origen LLM): 1
- operacion_omitida (origen LLM): 1
