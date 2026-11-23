# Evidencia E6/E7 — demostración Academia Aurora (DEMO, ficticia)

Navegador real (Edge, Playwright), API y base de datos locales, emisor de identidad **falso** de pruebas, proveedor LLM **simulado**. Sin datos reales ni llamadas a proveedores externos. Resultado: **18/18 comprobaciones**.

| Paso | Comprobación | Captura |
|---|---|---|
| 1 | El editor crea la campaña (correo + Instagram, 300.00 USD) | — |
| 2 | Al enviar el brief se usan solo versiones autorizadas de la KB (fuentes visibles) | a1 |
| 3 | Estrategia: hechos con fuente, hipótesis, segmentos, posicionamiento, reparto **propuesto** | a1 |
| 4 | El autor no puede aprobar su estrategia | — |
| 5 | Aprueba otro usuario (aprobador), que ve proveedor, modelo, tokens y costo | — |
| 6 | Contenido por canal (correo con asunto, Instagram) | a2 |
| 7–8 | El verificador bloquea la variante con «solo hoy», «20%», «descuento», «89 usd», «precio especial» | a2 |
| 9 | Corrección humana → nueva versión → «Revalidar» → pasa a revisión | a3 |
| 10 | Otro usuario aprueba; la verificación se repite al aprobar | a4 |
| 11 | Se cambia el precio del curso en la KB y se aprueba la nueva versión | — |
| 12 | Estrategia y contenido aprobados quedan «Requiere revalidación (fuente sustituida)» | a5, a6 (oscuro) |
| — | Uso de IA: ejecuciones `strategy`/`content`; Groq y Gemini «No configurado» | a7 |
| — | Lector en móvil (390 px): ve el contenido, no el consumo; sin desplazamiento horizontal | a8 |
| 13 | Otra empresa no ve la campaña (la API devuelve 404; cubierto también en pruebas) | — |

Evaluación de proveedores con el mismo corpus: `evaluacion-proveedores.md` (solo simulado; Groq/Gemini pendientes).
