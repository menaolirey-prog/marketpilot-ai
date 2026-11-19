# ADR-0001 — Proveedor de identidad para E2

**Estado:** PROPUESTA (no aceptada). Pendiente de verificar precios, términos y residencia de datos con la documentación vigente de cada proveedor antes de aceptar. Esta propuesta **no se ha comprobado contra los sitios de los proveedores**: las valoraciones de costo son cualitativas.
**Contexto:** `ARQUITECTURA_MARKETPILOT.md` §4 (supuesto A3). E1 no implementa autenticación.

## Requisitos
1. Estándar OIDC/OAuth2 (Authorization Code + PKCE), JWT firmado con JWKS: el backend solo depende del estándar, no de un SDK propietario.
2. MFA disponible. Tokens de acceso de vida corta, rotación de refresh tokens.
3. El proveedor **solo autentica**. Tenant y rol salen de nuestra tabla `memberships` (D6 y ARQUITECTURA §4); no se confía en claims de tenant/rol del token.
4. Costo predecible para pocos tenants y pocas decenas de usuarios; salida posible (portabilidad de usuarios).
5. Residencia/tratamiento de datos compatible con B2 (por definir con CIIA2).

## Alternativas

| Opción | Seguridad | Costo | Compatibilidad | Complejidad | Notas |
|---|---|---|---|---|---|
| **Keycloak** (autoalojado) | Alta si se opera bien; el parcheo y la configuración son tuyos | Sin licencia; coste de operar y mantener | OIDC completo, organizaciones/realms | **Alta** (operación, actualizaciones, BD, backups) | Útil en desarrollo; pesado para un MVP en producción |
| **Zitadel** (nube o autoalojado) | Alta; MFA/passkeys; auditoría | Plan gratuito/pago en nube: **verificar**; autoalojado sin licencia | OIDC; "organizaciones" nativas encajan con multiempresa | Media | Permite empezar gestionado y migrar a autoalojado |
| **Auth0** (gestionado) | Alta; muy madurado; MFA, detección de abusos | Suele escalar con usuarios activos: **verificar**; puede encarecerse | OIDC; amplia documentación | **Baja** | Riesgo de dependencia comercial y coste a escala |
| **Microsoft Entra External ID** | Alta | **Verificar** | OIDC; óptimo si CIIA2 ya usa Microsoft | Media (curva propia) | Interesante si CIIA2 opera con Microsoft 365 |
| **AWS Cognito** | Media-alta; configuración con aristas | Suele ser económico a baja escala: **verificar** | OIDC; personalización limitada | Media | Atado al ecosistema AWS |

## Propuesta
- **Contrato:** el backend valida JWT de **cualquier** proveedor OIDC por configuración (`issuer`, `audience`, JWKS), con lista cerrada de algoritmos (`RS256`/`ES256`; nunca `none`/`HS*`), verificación de `iss`, `aud`, `exp`, `nbf`, y caché de JWKS con rotación. Así el proveedor es reemplazable.
- **Pruebas en E2 sin proveedor real:** JWKS y tokens de prueba generados localmente en CI (determinista, sin red). Un Keycloak en contenedor es opcional para pruebas manuales, no obligatorio en CI.
- **Primera opción de producción:** **Zitadel** (nube gestionada al inicio), con **Auth0** como alternativa si se prioriza soporte comercial y se acepta el costo. Confianza **media**: depende de verificar precios, SLA y residencia.
- **Decisión que necesito de ti antes de E2:** (1) aceptar la propuesta o elegir otra; (2) si CIIA2 ya usa un proveedor corporativo (p. ej. Microsoft 365) y desea federarlo; (3) requisito de residencia de datos.

## Datos que se almacenan
`users(id, idp_issuer, idp_subject, email)` con único `(issuer, subject)`. Sin contraseñas ni secretos del IdP en nuestra BD.

## Consecuencias
Tenant/rol bajo control propio y auditable; cambiar de proveedor implica reasociar `idp_subject` (migración de usuarios), no reescribir autorización.
