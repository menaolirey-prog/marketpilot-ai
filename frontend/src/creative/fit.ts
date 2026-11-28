/** Reduce la tipografía hasta que todo el texto quepa. Si no cabe sin bajar del mínimo legible, falla. */
export function fitPiece(piece: HTMLElement): boolean {
  const area = piece.querySelector<HTMLElement>("[data-fit]")!;
  const texts = [...area.querySelectorAll<HTMLElement>("h1, .body")];
  // El texto corto puede crecer para ocupar el espacio; el largo se reduce.
  const start = Number(getComputedStyle(piece).getPropertyValue("--grow")) || 1;
  for (let scale = start; scale >= 0.549; scale -= 0.025) {
    piece.style.setProperty("--s", scale.toFixed(3));
    if (texts.some((t) => parseFloat(getComputedStyle(t).fontSize) < 26)) return false;
    const box = area.getBoundingClientRect();
    const fits =
      texts.every((t) => {
      const r = t.getBoundingClientRect();
      return t.scrollWidth <= t.clientWidth + 1 && r.top >= box.top - 1 && r.bottom <= box.bottom + 1;
    });
    if (fits) return true;
  }
  return false;
}
