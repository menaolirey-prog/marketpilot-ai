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

window.renderPiece = async (data) => {
  flushSync(() => root.render(<Piece d={data} />));
  await document.fonts.ready;
  await Promise.all([...document.images].map((img) => img.decode().catch(() => undefined)));
  return fitPiece(document.querySelector<HTMLElement>(".piece")!);
};
