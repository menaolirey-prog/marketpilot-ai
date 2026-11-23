# Evaluación de proveedores (corpus ficticio)

Mismos 5 escenarios y 2 agentes para cada proveedor. Sin datos reales.

## Proveedores no evaluados

- **groq**: pendiente: falta --allow-network
- **gemini**: pendiente: falta --allow-network

## Resumen por proveedor

| Proveedor | Ejecuciones | JSON válido | Reglas OK | Cobertura canales | Afirmaciones bloqueadas | Restricciones de marca | Latencia media (ms) | Tokens | Costo estimado | Calidad (revisión humana) |
|---|---|---|---|---|---|---|---|---|---|---|
| mock | 10 | 10/10 | 10/10 | 100% | 0 en 5 lotes | 0 | 0 | 12820 | 0 (simulado o nivel gratuito) | pendiente |

## Detalle

| Proveedor | Escenario | Agente | Resultado | Problemas | Bloqueadas | Latencia | Tokens |
|---|---|---|---|---|---|---|---|
| mock | educacion | strategy | ok | — | 0 | 0 | 1056 |
| mock | educacion | content | ok | — | 0 | 0 | 1642 |
| mock | inmobiliaria | strategy | ok | — | 0 | 0 | 1044 |
| mock | inmobiliaria | content | ok | — | 0 | 0 | 1627 |
| mock | ecommerce | strategy | ok | — | 0 | 0 | 1021 |
| mock | ecommerce | content | ok | — | 0 | 0 | 1602 |
| mock | servicios | strategy | ok | — | 0 | 0 | 867 |
| mock | servicios | content | ok | — | 0 | 0 | 1295 |
| mock | b2b | strategy | ok | — | 0 | 0 | 1030 |
| mock | b2b | content | ok | — | 0 | 0 | 1636 |

No se declara superioridad de ningún proveedor sin evaluar ambos con los mismos escenarios y revisión humana de calidad.
