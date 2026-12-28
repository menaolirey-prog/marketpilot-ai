// Capturas de todas las pantallas: escritorio (1440 px) y móvil (390 px), tema claro y oscuro.
// Se ejecuta con Playwright MCP (browser_run_code_unsafe, parámetro `filename`) DENTRO de una sesión ya iniciada
// en la empresa demo Academia Aurora. No contiene credenciales: el inicio de sesión lo hace la persona o el MCP.
// Salida: docs/evidence/ui/<fecha>/<tanda>/<tema>-<escritorio|movil>/<NN>-<pantalla>.png
// Cambie TANDA ("antes" | "despues") y FECHA antes de ejecutar.
async (page) => {
  const FECHA = "2026-12-17";
  const TANDA = "despues";
  const RAIZ = "C:/Users/Jimena/Desktop/marketing CIIA/MarketPilot-Workspace/marketpilot/docs/evidence/ui";
  // [sección del menú, pestaña, archivo]. El archivo conserva el nombre de la tanda «antes» para compararlas lado a lado.
  const PANTALLAS = [
    ["Tu semana", null, "tu-semana"], ["Resultados", "Resumen", "dashboard"], ["Contenido", "Campañas", "campanas"],
    ["Contenido", "Estudio creativo", "estudio-creativo"], ["Contenido", "Tendencias", "tendencias"], ["Clientes", "WhatsApp", "whatsapp"],
    ["Clientes", "CRM", "crm"], ["Clientes", "Agenda", "agenda"], ["Resultados", "Analítica", "analitica"], ["Contenido", "Calendario", "calendario"],
    ["Configuración", "Agentes IA", "agentes-ia"], ["Mi empresa", "Información", "informacion-empresarial"],
    ["Mi empresa", "Productos y servicios", "productos-y-servicios"], ["Mi empresa", "Aprobaciones", "aprobaciones"],
    ["Configuración", "Equipo", "equipo"], ["Configuración", "Integraciones", "integraciones"], ["Configuración", "General e IA", "configuracion"],
  ];
  const VISTAS = [
    { nombre: "escritorio", ancho: 1440, alto: 900 },
    { nombre: "movil", ancho: 390, alto: 844 },
  ];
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
        const [seccion, pestana, archivo] = PANTALLAS[i];
        const nombre = pestana ?? seccion;
        try {
          await abrirMenuSiHaceFalta(vista);
          await nav.getByRole("button", { name: seccion, exact: true }).click();
          if (pestana) await page.getByRole("navigation", { name: seccion }).getByRole("button", { name: pestana, exact: true }).click();
          await page.waitForLoadState("networkidle").catch(() => {});
          await page.waitForTimeout(700);
          // En móvil, espera a que el menú lateral termine de cerrarse (el navegador automático anima despacio).
          if (vista.ancho < 700) {
            await page.waitForFunction(() => {
              const s = document.querySelector(".sidebar");
              return !s || getComputedStyle(s).visibility === "hidden";
            }, null, { timeout: 5000 }).catch(() => {});
          }
          const n = String(i + 1).padStart(2, "0");
          const path = `${RAIZ}/${FECHA}/${TANDA}/${tema}-${vista.nombre}/${n}-${archivo}.png`;
          // Chrome no captura más de 16 384 px de alto: las páginas más largas se recortan a 16 000.
          const alto = await page.evaluate(() => document.documentElement.scrollHeight);
          await page.screenshot(alto > 16000 ? { path, fullPage: true, clip: { x: 0, y: 0, width: vista.ancho, height: 16000 } } : { path, fullPage: true });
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
