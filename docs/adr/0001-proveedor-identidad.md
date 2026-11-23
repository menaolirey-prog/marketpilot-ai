# ADR-0001 — Proveedor de identidad para E2

**Estado:** PROPUESTA. Zitadel es el proveedor **preferente** y Auth0 la **alternativa**; **no se aprueba ninguna integración** hasta resolver los puntos "NO CONFIRMADO" y el criterio de aceptación de E2.
**Fecha de la verificación:** 2026-11-19, sobre páginas oficiales. Precios y límites cambian: **volver a comprobarlos antes de aceptar este ADR** y antes de contratar.
**Contexto:** `ARQUITECTURA_MARKETPILOT.md` §4 (suposición A3). E1 no implementa autenticación.

## Requisitos
1. OIDC estándar (Authorization Code + PKCE) y JWT verificable con JWKS; el backend no depende de un SDK propietario.
2. MFA disponible. Tokens de vida corta.
3. El proveedor **solo autentica**. Tenant y rol salen de nuestra tabla `memberships`; **no se confía en claims de tenant/rol del token** ni se mapea 1:1 cada tenant a una "organización" del proveedor (así los límites de organizaciones del plan no limitan el producto).
4. Costo predecible a pocos usuarios y salida posible.
5. Residencia y tratamiento de datos compatibles con B2 (por definir con CIIA2).

## Comparación Zitadel vs Auth0

Leyenda: ✔ confirmado en fuente oficial · ? NO CONFIRMADO.

| Criterio | Zitadel | Auth0 |
|---|---|---|
| **OIDC** | ✔ discovery en `{dominio}/.well-known/openid-configuration`; PKCE solo `S256`. Insignia "OpenID certified" visible, sin comprobar la lista oficial ([endpoints](https://zitadel.com/docs/apis/openidoauth/endpoints)) | ✔ JWKS en `https://{dominio}/.well-known/jwks.json` ([JWKS](https://auth0.com/docs/secure/tokens/json-web-tokens/json-web-key-sets)); discovery y PKCE: ? no localizados |
| **JWT y JWKS** | ✔ JWKS en `{dominio}/oauth/v2/keys`; claves rotables sin aviso (cachear y refrescar). Access token JWT u opaco según configuración; algoritmos de firma: ? | ✔ firma RS256 (también HS256, que no usaremos); recomienda cachear y refrescar ante `kid` desconocido; ✔ la API debe validar `org_id` si se usan organizaciones ([tokens de organizaciones](https://auth0.com/docs/manage-users/organizations/using-tokens)) |
| **MFA** | ✔ TOTP, U2F, OTP por email y SMS (SMS requiere Twilio), passkeys, "Force MFA". Por plan: ? (el plan Free dice "all security features") | ✔ amplia lista de factores ([MFA](https://auth0.com/docs/secure/multi-factor-authentication)), pero **sujetos al plan**; la tabla de precios marca los factores "Pro" y "Enterprise" como **no disponibles en Free** |
| **Multiempresa** | ✔ Organizaciones con pool de usuarios propio y políticas heredables/sobrescribibles (MFA, IdP, branding). Usuario en varias orgs y claim con id de org: ? | ✔ Organizations con claim `org_id`; **Free: 5 organizaciones**; B2C 10; B2B ilimitadas "sujeto a límites del sistema" ([precios](https://auth0.com/pricing)) |
| **Plan gratuito** | ✔ US$0, **100 DAU**, 3 IdP externos, 1 instancia ([precios](https://zitadel.com/pricing)). Qué ocurre al exceder: ? | ✔ **25.000 MAU**, 5 organizaciones, 1 dominio propio (requiere verificación con tarjeta). Qué ocurre al exceder: ?. Tenants gratuitos inactivos 150 días se programan para borrado ([datos](https://auth0.com/docs/secure/data-privacy-and-compliance/data-processing)) |
| **Costo al escalar** | ✔ Pro **US$100/mes con 25.000 DAU**. Precio por DAU adicional: ? (la calculadora muestra una cifra sin unidad clara) | ✔ desde US$35 (B2C Essentials), US$150 (B2B Essentials), US$240/US$800 (Professional); Enterprise a consultar; entre escalones se factura el siguiente |
| **Regiones** | ✔ nube en UE, Suiza o Global según [/gdpr](https://zitadel.com/gdpr); la página de precios menciona además US y Australia: **hay discrepancia, aclarar** | ✔ nube pública en EE. UU., Reino Unido, Europa, Australia, Japón y Canadá; privada en "más de 60 regiones" ([despliegue](https://auth0.com/platform/cloud-deployment)). Residencia por región: ? |
| **Tratamiento de datos** | ✔ DPA con cláusulas tipo, subprocesadores y certificaciones (ISO 27001, SOC 2 tipo II) citados en [/gdpr](https://zitadel.com/gdpr); documentos en trust.zitadel.com **no revisados** | DPA y subprocesadores: ? no localizados |
| **Autoalojamiento** | ✔ AGPLv3 (comunidad) o licencia comercial; hay discrepancia Apache/AGPL en las páginas. Revisar la licencia antes de usarlo | No aplica (privado solo en Enterprise) |
| **Integración FastAPI/React** | ? sin SDK oficial para Python localizado; SPA con PKCE documentada | ? quickstarts concretos no confirmados |

**Lectura:**
- Zitadel es suficiente para el MVP con **cuenta gratuita de 100 DAU** (el recuento es por inicios de sesión diarios; los usuarios de servicio podrían contar, sin confirmar) y escala con un precio fijo conocido (US$100 con 25.000 DAU). Su modelo de organizaciones es una ventaja, que no usaremos como fuente de autorización.
- Auth0 ofrece un nivel gratuito mayor (25.000 MAU) pero **sin MFA de nivel Pro/Enterprise en Free** y con topes de organizaciones; al escalar, el costo y las condiciones requieren contacto comercial.
- Con 100 DAU, el plan gratuito de Zitadel es pequeño para un SaaS en crecimiento: el piloto con CIIA2 cabría, el crecimiento requeriría Pro.

## Contrato de autenticación (independiente del proveedor)
El backend implementa **solo** esta interfaz; cambiar de proveedor es configuración:
- Configuración: `issuer`, `audience`, `jwks_uri` (derivado del discovery), algoritmos permitidos.
- Validación: firma por JWKS con lista cerrada `RS256`/`ES256` (rechazar `none` y `HS*`), `iss`, `aud`, `exp`, `nbf`; caché del JWKS con refresco ante `kid` desconocido y límite de frecuencia.
- Identidad usada: el par **(`iss`, `sub`)** (y `email`/`email_verified` informativos). Se almacena `users(idp_issuer, idp_subject)` con unicidad conjunta (migración 0004, E2.2-b). El `sub` solo es único dentro de su emisor (OIDC Core §2): dos emisores pueden reutilizar el mismo `sub` y son personas distintas. El `iss` debe provenir de la lista de emisores configurada, comparado como cadena exacta (`https://…`, sin normalizar). El correo **nunca** identifica ni autentica a nadie y no es único.
- **No** se usan claims de tenant, rol u organización del token para autorizar; la membresía se resuelve en nuestra BD (T-AUTH y T-ISO de la arquitectura).
- Frontend: Authorization Code + PKCE (S256) con una librería OIDC genérica, sin SDK propietario.
- Pruebas de E2: tokens y JWKS **generados localmente**, sin proveedor real ni red.

## Pendientes antes de aceptar la integración
1. Confirmar con documentación vigente: algoritmos de firma de Zitadel, usuario en varias organizaciones, qué pasa al exceder el plan gratuito de ambos, y precio por DAU extra.
2. Aclarar regiones de Zitadel (precios vs /gdpr) y revisar su DPA y subprocesadores (trust.zitadel.com); requisitos de residencia de CIIA2 (B2).
3. Confirmar la licencia aplicable si se opta por autoalojar.
4. Validar una prueba técnica de integración con FastAPI (validación JWT por JWKS) y React (PKCE) en E2, **sin datos reales de CIIA2**.
5. Decisión formal del responsable técnico.

## Consecuencias
Tenant y rol bajo control propio y auditable; el riesgo de dependencia se limita a la migración del par `(idp_issuer, idp_subject)`.

*Enmienda E2.2-b:* la identidad pasa de `sub` a `(iss, sub)`; el PostgreSQL de la capa de autenticación (rol `mp_auth`) es un componente de confianza que solo recibe pares ya verificados criptográficamente (ver `docs/e2/E2.2b-identidad-aprovisionamiento.md`).
