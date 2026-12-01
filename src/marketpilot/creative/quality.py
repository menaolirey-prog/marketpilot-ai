"""Measurable checks on a rendered piece, read from the live page. They cover geometry, text size,
contrast over solid backgrounds, logo, URL and photo resolution. They do NOT judge beauty, meaning,
deformed objects or legibility over a photograph: those stay in the human review list."""

from collections.abc import Sequence
from typing import Any

from marketpilot.creative import focus

HUMAN_REVIEW = (
    "Legibilidad del texto sobre fotografías.",
    "Recorte de la foto: el aviso automático solo mide la zona con más brillo y detalle.",
    "Objetos, personas o letras deformadas en las imágenes.",
    "Marcas de agua o logotipos ajenos.",
    "Coherencia entre imagen y mensaje, y calidad creativa.",
)

# Sizes are in design pixels of a 1080 px wide canvas (1200 for the horizontal format).
PROBE = """() => {
  const W = innerWidth, H = innerHeight, out = [];
  const add = (code, detail) => out.push({ code, detail });
  const box = (e) => e.getBoundingClientRect();
  const wide = W > H;
  const texts = [...document.querySelectorAll('.fg h1, .fg .body, .fg .body li, .fg .cta, .fg .kicker')];
  for (const e of texts) {
    const r = box(e), size = parseFloat(getComputedStyle(e).fontSize), name = e.tagName.toLowerCase() + '.' + e.className;
    if (r.left < -1 || r.top < -1 || r.right > W + 1 || r.bottom > H + 1) add('texto_fuera_del_lienzo', name);
    else if (Math.min(r.left, r.top, W - r.right, H - r.bottom) < (wide ? 28 : 36)) add('margen_insuficiente', name);
    if (e.scrollWidth > e.clientWidth + 2) add('texto_desbordado', name);
    if (size < (wide ? 22 : 26)) add('texto_pequeno', name + ' ' + Math.round(size) + ' px');
  }
  const rgb = (c) => (c.match(/[\\d.]+/g) || []).map(Number);
  const lum = ([r, g, b]) => [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; })
    .reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i], 0);
  const piece = document.querySelector('.piece');
  const overPhoto = document.querySelector('.fg .visual .shot') && getComputedStyle(document.querySelector('.fg .visual')).position === 'absolute';
  if (!overPhoto) {
    for (const e of texts) {
      let node = e, back = null;
      while (node && node !== document.body) {
        const c = rgb(getComputedStyle(node).backgroundColor);
        if (c.length >= 3 && (c.length < 4 || c[3] > 0.9) && getComputedStyle(node).backgroundColor.startsWith('rgb')) { back = c; break; }
        node = node.parentElement;
      }
      if (!back) { const c = rgb(getComputedStyle(piece.querySelector('.bg')).backgroundColor); if (c.length >= 3) back = c; }
      const front = rgb(getComputedStyle(e).color);
      if (!back || front.length < 3) continue;
      const [a, b] = [lum(front), lum(back)].sort((x, y) => y - x);
      const ratio = (a + 0.05) / (b + 0.05);
      const large = parseFloat(getComputedStyle(e).fontSize) >= 32;
      if (ratio < (large ? 3 : 4.5)) add('contraste_bajo', e.tagName.toLowerCase() + '.' + e.className + ' ' + ratio.toFixed(1) + ':1');
    }
  }
  const blocks = ['.fg > header', '.fg > main', '.fg > footer', '.fg > .mini'].map((s) => [s, document.querySelector(s)]).filter(([, e]) => e);
  for (let i = 0; i < blocks.length; i++) for (let j = i + 1; j < blocks.length; j++) {
    const a = box(blocks[i][1]), b = box(blocks[j][1]);
    if (Math.min(a.right, b.right) - Math.max(a.left, b.left) > 4 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 4) add('bloques_superpuestos', blocks[i][0] + ' / ' + blocks[j][0]);
  }
  const logo = document.querySelector('.mark img');
  if (logo && box(logo).height < (wide ? 48 : 56)) add('logo_pequeno', Math.round(box(logo).height) + ' px de alto');
  for (const u of document.querySelectorAll('.fg .url')) {
    const r = box(u), line = parseFloat(getComputedStyle(u).lineHeight) || r.height;
    if (Math.round(r.height / line) > 1 || r.right > W || u.textContent.indexOf('://') < 0) add('url_incompleta_o_partida', u.textContent);
  }
  for (const img of document.querySelectorAll('.fg img.shot, .fg img.mini, .bg img')) {
    const r = box(img);
    const scale = Math.max(r.width / img.naturalWidth, r.height / img.naturalHeight);
    if (scale > 1.35) add('foto_ampliada', 'x' + scale.toFixed(2));
  }
  return out;
}"""


# A crop that keeps less than this share of the salient subject box is reported.
MIN_SUBJECT_KEPT = 0.55


def probe(page: Any, subjects: Sequence[focus.Focus] = ()) -> list[dict[str, str]]:
    findings = list(page.evaluate(PROBE))
    crops = page.evaluate(
        "() => [...document.querySelectorAll('.fg img[data-window]')].map(i => "
        "({ index: Number(i.dataset.index), window: i.dataset.window.split(',').map(Number) }))"
    )
    for crop in crops:
        if 0 <= crop["index"] < len(subjects):
            left, top, right, bottom = crop["window"]
            kept = focus.covered(subjects[crop["index"]].box, (left, top, right, bottom))
            if kept < MIN_SUBJECT_KEPT:
                findings.append(
                    {
                        "code": "recorte_pierde_sujeto",
                        "detail": f"se ve el {kept:.0%} de la zona principal",
                    }
                )
    return findings
