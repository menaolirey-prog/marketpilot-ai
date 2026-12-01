// Iconos e ilustraciones propios (sin dependencias). No llevan rótulos, cifras ni gráficas de resultados:
// ilustran el tema sin añadir afirmaciones.

export type Topic = "document" | "sort" | "chat" | "branch" | "flow";

const RULES: [RegExp, Topic][] = [
  [/chatbot|asistente|conversa|atenci[oó]n al cliente/i, "chat"],
  [/clasificaci|procesamiento|informaci[oó]n/i, "sort"],
  [/documento|reporte|informe/i, "document"],
  [/dependen|cada proyecto|alcance|necesidades/i, "branch"],
];

/** El icono se elige por las palabras del propio texto aprobado; sin coincidencia, un flujo genérico. */
export const topicOf = (text: string): Topic => RULES.find(([rule]) => rule.test(text))?.[1] ?? "flow";

const ICONS: Record<Topic, string> = {
  document: "M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6",
  sort: "M4 5h16l-6 7v6l-4 2v-8z",
  chat: "M4 5h16v11H10l-5 4v-4H4zM8 10h.01M12 10h.01M16 10h.01",
  branch: "M3 12h6M9 12c4 0 3-7 8-7M9 12h8M9 12c4 0 3 7 8 7M18.5 3.500h3v3h-3zM18.5 10.500h3v3h-3zM18.5 17.500h3v3h-3z",
  flow: "M4 4h6v6H4zM14 14h6v6h-6zM10 7h7v7M7 10v7h7",
};

export function Glyph({ topic }: { topic: Topic }) {
  return (
    <svg className="glyph" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICONS[topic]} />
    </svg>
  );
}

/** Icono grande dentro de un nodo, para las composiciones. */
function Node({ x, y, size, topic, solid = false }: { x: number; y: number; size: number; topic: Topic; solid?: boolean }) {
  const pad = size * 0.22;
  return (
    <g transform={`translate(${x} ${y})`}>
      <rect width={size} height={size} rx={size * 0.22} className={solid ? "n-solid" : "n-card"} />
      <svg x={pad} y={pad} width={size - 2 * pad} height={size - 2 * pad} viewBox="0 0 24 24" fill="none" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" className={solid ? "i-solid" : "i-card"}>
        <path d={ICONS[topic]} />
      </svg>
    </g>
  );
}

const svg = (width: number, height: number, children: React.ReactNode) => (
  <svg className="art" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="xMidYMid meet" aria-hidden="true">{children}</svg>
);

/** Tareas distintas que pasan por un proceso: documentos y mensajes entran, información ordenada sale. */
export function Pipeline() {
  return svg(900, 360, (
    <>
      <path className="wire" d="M150 80 C300 80 300 180 380 180 M150 280 C300 280 300 180 380 180 M520 180 C600 180 600 80 750 80 M520 180 C600 180 600 280 750 280" />
      {[[262, 111], [262, 249], [640, 111], [640, 249]].map(([x, y]) => <circle key={`${x}-${y}`} cx={x} cy={y} r="9" className="dot" />)}
      <Node x={30} y={20} size={120} topic="document" />
      <Node x={30} y={220} size={120} topic="chat" />
      <circle cx="450" cy="180" r="112" className="halo" />
      <Node x={366} y={96} size={168} topic="flow" solid />
      <Node x={750} y={20} size={120} topic="sort" />
      <Node x={750} y={220} size={120} topic="branch" />
    </>
  ));
}

/** El mismo flujo en vertical, para el panel lateral de la pieza horizontal. */
export function PipelineTall() {
  return svg(480, 600, (
    <>
      <path className="wire" d="M100 130 C100 230 240 200 240 260 M380 130 C380 230 240 200 240 260 M240 340 C240 400 100 370 100 470 M240 340 C240 400 380 370 380 470" />
      <circle cx="240" cy="300" r="128" className="halo" />
      <Node x={25} y={20} size={150} topic="document" />
      <Node x={305} y={20} size={150} topic="chat" />
      <Node x={140} y={200} size={200} topic="flow" solid />
      <Node x={25} y={430} size={150} topic="sort" />
      <Node x={305} y={430} size={150} topic="branch" />
    </>
  ));
}

/** Conversación abstracta: burbujas sin texto. */
export function Conversation() {
  return svg(900, 430, (
    <>
      <path className="n-card" d="M40 30h480a34 34 0 0 1 34 34v82a34 34 0 0 1-34 34H130l-62 46v-46H40A34 34 0 0 1 6 146V64a34 34 0 0 1 34-34z" />
      <rect x="62" y="76" width="360" height="22" rx="11" className="bar-soft" />
      <rect x="62" y="122" width="250" height="22" rx="11" className="bar-soft" />
      <path className="n-solid" d="M380 220h480a34 34 0 0 1 34 34v82a34 34 0 0 1-34 34h-28v46l-62-46H380a34 34 0 0 1-34-34v-82a34 34 0 0 1 34-34z" />
      {[470, 540, 610].map((x) => <circle key={x} cx={x} cy="295" r="17" className="dot-on" />)}
      <Node x={720} y={26} size={150} topic="chat" />
    </>
  ));
}

/** Un mismo punto de partida y recorridos distintos: cada proyecto tiene su propio camino. */
export function Paths() {
  return svg(900, 430, (
    <>
      <path className="wire" d="M200 215 C330 215 330 75 520 75 H700 M200 215 H700 M200 215 C330 215 330 355 520 355 H700" />
      <circle cx="140" cy="215" r="92" className="halo" />
      <Node x={70} y={145} size={140} topic="branch" solid />
      <circle cx="750" cy="75" r="56" className="n-card" />
      <rect x="696" y="161" width="108" height="108" rx="22" className="n-card" />
      <path d="M750 295l62 108H688z" className="n-card" />
      <circle cx="750" cy="75" r="17" className="dot" />
      <rect x="733" y="198" width="34" height="34" rx="7" className="dot" />
      <path d="M750 340l20 36h-40z" className="dot" />
    </>
  ));
}

/** Pendientes que se acumulan desordenados: ilustra un problema sin cifras ni rótulos. */
export function Pile() {
  const cards: [number, number, number, Topic][] = [[120, 70, -12, "document"], [330, 150, 9, "chat"], [540, 60, -5, "sort"], [200, 220, 6, "sort"], [480, 230, -10, "document"]];
  return svg(900, 430, (
    <>
      {cards.map(([x, y, turn, topic]) => (
        <g key={`${x}-${y}`} transform={`rotate(${turn} ${x + 100} ${y + 75})`}>
          <rect x={x} y={y} width="210" height="150" rx="26" className="n-card" />
          <Node x={x + 22} y={y + 30} size={90} topic={topic} />
          <rect x={x + 128} y={y + 52} width="60" height="14" rx="7" className="bar-soft" />
          <rect x={x + 128} y={y + 84} width="44" height="14" rx="7" className="bar-soft" />
        </g>
      ))}
    </>
  ));
}

/** Criterios que se revisan uno por uno: marcas y barras sin texto; el último queda por decidir. */
export function Checklist() {
  return svg(900, 430, (
    <>
      {[20, 160, 300].map((y, i) => (
        <g key={y}>
          <rect x="110" y={y} width="680" height="110" rx="28" className="n-card" />
          <circle cx="178" cy={y + 55} r="32" className={i < 2 ? "n-solid" : "halo"} />
          {i < 2 ? <path d={`M162 ${y + 56}l12 12 22-24`} fill="none" stroke="#fff" strokeWidth="8" strokeLinecap="round" strokeLinejoin="round" /> : null}
          <rect x="244" y={y + 34} width={[420, 340, 380][i]} height="16" rx="8" className="bar-soft" />
          <rect x="244" y={y + 64} width={[260, 300, 200][i]} height="16" rx="8" className="bar-soft" />
        </g>
      ))}
    </>
  ));
}

/** Tareas que vuelven en ciclo y una sola que se aparta para mirarla de cerca. Sin rótulos. */
export function Pick() {
  const ring = [-90, -30, 30, 90, 150, 210].map((deg) => [250 + 175 * Math.cos((deg * Math.PI) / 180), 230 + 175 * Math.sin((deg * Math.PI) / 180)] as const);
  return svg(900, 460, (
    <>
      <circle cx="250" cy="230" r="175" className="wire" />
      <path d="M236 211a38 38 0 1 1-8 40M228 251l-2-24 23 6" fill="none" className="loop" />
      {ring.map(([x, y], i) => (i === 1 ? null : <Node key={i} x={x - 46} y={y - 46} size={92} topic="document" />))}
      <path className="link" d="M402 142C480 120 520 150 566 188" fill="none" />
      <path className="link" d="M545 160l24 30-38 6" fill="none" />
      <circle cx="722" cy="250" r="168" className="halo" />
      <Node x={610} y={138} size={224} topic="document" solid />
    </>
  ));
}

/** Un proceso concreto dentro del conjunto, visto desde tres ángulos: repetición, herramientas y personas. */
export function Focus() {
  const cells = [0, 1, 2].flatMap((row) => [0, 1, 2, 3].map((col) => [col, row] as const));
  const facets: [number, string][] = [
    [80, "M19 8a8 8 0 0 0-14 2M5 16a8 8 0 0 0 14-2M19 3v5h-5M5 21v-5h5"],
    [240, "M4 7h10M18 7h2M4 17h2M10 17h10M14 4v6M6 14v6"],
    [400, "M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0"],
  ];
  return svg(480, 520, (
    <>
      {cells.map(([col, row]) => (
        <rect key={`${col}-${row}`} x={36 + col * 106} y={14 + row * 76} width="90" height="60" rx="14" className={col === 1 && row === 2 ? "n-solid" : "cell"} />
      ))}
      <path className="link" d="M187 226v62M187 288H80v62M187 288h53v62M187 288h213v62" fill="none" />
      {facets.map(([x, d]) => (
        <g key={x}>
          <circle cx={x} cy="420" r="70" className="n-card" />
          <svg x={x - 40} y={380} width="80" height="80" viewBox="0 0 24 24" fill="none" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="i-card"><path d={d} /></svg>
        </g>
      ))}
    </>
  ));
}

export function Arrow() {
  return (
    <svg className="arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M4 12h16M14 6l6 6-6 6" />
    </svg>
  );
}
