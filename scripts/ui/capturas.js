// Capturas de las 16 pantallas: escritorio (1440 px) y móvil (390 px), tema claro y oscuro.
// Se ejecuta con Playwright MCP (browser_run_code_unsafe, parámetro `filename`) DENTRO de una sesión ya iniciada
// en la empresa demo Academia Aurora. No contiene credenciales: el inicio de sesión lo hace la persona o el MCP.
// Salida: docs/evidence/ui/<fecha>/<tanda>/<tema>-<escritorio|movil>/<NN>-<pantalla>.png
// Cambie TANDA ("antes" | "despues") y FECHA antes de ejecutar.
async (page) => {
  const FECHA = "2026-12-11";
  const TANDA = "antes";
  const RAIZ = "C:/Users/Jimena/Desktop/marketing CIIA/MarketPilot-Workspace/marketpilot/docs/evidence/ui";
  const PANTALLAS = [
    "Dashboard", "Campañas", "Estudio creativo", "Tendencias", "WhatsApp", "CRM", "Agenda", "Analítica",
    "Calendario", "Agentes IA", "Información empresarial", "Productos y servicios", "Aprobaciones", "Equipo",
    "Integraciones", "Configuración",
  ];
  const VISTAS = [
    { nombre: "escritorio", ancho: 1440, alto: 900 },
    { nombre: "movil", ancho: 390, alto: 844 },
  ];
  const slug = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "-");
  const nav = page.getByRole("navigation", { name: "Secciones" });
  const informe = { guardadas: 0, fallos: [] };

  async function abrirMenuSiHaceFalta(vista) {
    if (vista.ancho < 700) {
      const abrir = page.getByRole("button", { name: "Abrir el menú" });
      if (await abrir.count()) await abrir.first().click();
      await page.waitForTimeout(250);
    }
  }
  async function temaActual() {
    return (await page.evaluate(() => document.documentElement.getAttribute("data-theme") || "")) || "claro";
  }
  async function ponerTema(vista, quiero) {
    const actual = await temaActual();
    if ((actual.includes("dark") || actual.includes("oscuro")) === (quiero === "oscuro")) return;
    await abrirMenuSiHaceFalta(vista);
    await page.getByRole("button", { name: /Cambiar a tema/ }).first().click();
    await page.waitForTimeout(250);
  }

  for (const tema of ["claro", "oscuro"]) {
    for (const vista of VISTAS) {
      await page.setViewportSize({ width: vista.ancho, height: vista.alto });
      await page.waitForTimeout(300);
      await ponerTema(vista, tema);
      // Si el menú móvil quedó abierto tras cambiar de tema, se cierra al elegir una pantalla.
      for (let i = 0; i < PANTALLAS.length; i++) {
        const nombre = PANTALLAS[i];
        try {
          await abrirMenuSiHaceFalta(vista);
          await nav.getByRole("button", { name: nombre, exact: true }).click();
          await page.waitForLoadState("networkidle").catch(() => {});
          await page.waitForTimeout(700);
          const n = String(i + 1).padStart(2, "0");
          await page.screenshot({
            path: `${RAIZ}/${FECHA}/${TANDA}/${tema}-${vista.nombre}/${n}-${slug(nombre)}.png`,
            fullPage: true,
          });
          informe.guardadas++;
        } catch (e) {
          informe.fallos.push(`${tema}/${vista.nombre}/${nombre}: ${String(e.message).split("\n")[0]}`);
        }
      }
    }
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  return informe;
}
