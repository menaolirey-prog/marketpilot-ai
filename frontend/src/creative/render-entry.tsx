// Punto de entrada del exportador del servidor: Chromium sin red carga este paquete y llama a renderPiece.
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { fitPiece } from "./fit";
import { Piece, type PieceData } from "./Piece";
import "./piece.css";
import "./visual.css";
import "./campaign.css";
import "./direction.css";

declare global {
  interface Window {
    renderPiece: (data: PieceData) => Promise<boolean>;
  }
}

const root = createRoot(document.getElementById("root")!);

/** Encuadra cada fotografía centrando su punto focal, tras fijar el tamaño final de los huecos. */
function focusCrops(data: PieceData) {
  for (const img of document.querySelectorAll<HTMLImageElement>(".fg img.shot, .fg img.mini")) {
    const index = (data.photos ?? []).indexOf(img.getAttribute("src") ?? "");
    const point = data.focus?.[index];
    if (!point) continue;
    const box = img.getBoundingClientRect();
    const w = img.offsetWidth || box.width, h = img.offsetHeight || box.height;
    const scale = Math.max(w / img.naturalWidth, h / img.naturalHeight);
    const place = (focal: number, size: number, frame: number) =>
      size - frame < 1 ? 0.5 : Math.min(1, Math.max(0, (focal * size - frame / 2) / (size - frame)));
    const px = place(point[0]!, img.naturalWidth * scale, w), py = place(point[1]!, img.naturalHeight * scale, h);
    img.style.objectPosition = `${(px * 100).toFixed(1)}% ${(py * 100).toFixed(1)}%`;
    // Ventana visible en fracciones de la foto: la usa el control de recorte.
    const vw = w / (img.naturalWidth * scale), vh = h / (img.naturalHeight * scale);
    img.dataset.index = String(index);
    img.dataset.window = [px * (1 - vw), py * (1 - vh), px * (1 - vw) + vw, py * (1 - vh) + vh].join(",");
  }
}

window.renderPiece = async (data) => {
  flushSync(() => root.render(<Piece d={data} />));
  await document.fonts.ready;
  await Promise.all([...document.images].map((img) => img.decode().catch(() => undefined)));
  const fits = fitPiece(document.querySelector<HTMLElement>(".piece")!);
  if (data.template === "direccion") focusCrops(data);
  return fits;
};
