// The typing character, redrawn from the owner's GIF so it can react:
// it types faster while its agent is thinking.
// Put your own file at web/hacker.gif and that is shown instead.

const W = '#f4eadb', K = '#080d0c';
let count = 0;

function finger(x, y, w, h, turn) {
  // rotation sits on the outer group because the CSS animation owns the inner transform
  return `<g class="finger"><rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${w / 2}" transform="rotate(${turn} ${x + w / 2} ${y})"/></g>`;
}

function keys() {
  let out = '';
  for (let r = 0; r < 4; r++) {
    const y = 418 + r * 15, inset = 62 - r * 17, n = 11, step = (640 - 2 * (inset + 88)) / n;
    for (let i = 0; i < n; i++) {
      const x = inset + 94 + i * step;
      out += `<rect class="key" style="animation-delay:-${((i * 7 + r * 5) % 13) / 9}s" x="${x.toFixed(1)}" y="${y}" width="${(step - 11).toFixed(1)}" height="8" rx="2"/>`;
    }
  }
  return out;
}

function digits(x, tone, rows) {
  let out = '';
  for (let r = 0; r < rows; r++) {
    let line = '';
    for (let i = 0; i < 9; i++) line += Math.random() < 0.5 ? '0' : '1';
    out += `<text x="${x}" y="${r * 19}" fill="${r % 3 === 1 ? tone : '#cfe9f3'}">${line}</text>`;
  }
  return out;
}

function draw(tone) {
  const id = `h${count++}`, rows = 14, loop = rows * 19;
  const lens = (cx, block = digits(cx - 42, tone, rows)) => `
    <g clip-path="url(#${id}-${cx})"><circle cx="${cx}" cy="192" r="35" fill="#04212f"/>
      <g stroke="none" font-family="Mono,monospace" font-size="17" font-weight="600">
        <g>${block}<g transform="translate(0 ${loop})">${block}</g><animateTransform attributeName="transform" type="translate" from="0 ${150 - loop}" to="0 150" dur="7s" repeatCount="indefinite"/></g>
      </g></g>
    <circle cx="${cx}" cy="192" r="35" fill="none"/>`;
  return `<svg viewBox="80 28 480 452" role="img" aria-label="Animated character typing on a keyboard">
  <defs>
    <radialGradient id="${id}-g"><stop offset="0" stop-color="${tone}"/><stop offset="1" stop-color="${tone}" stop-opacity="0"/></radialGradient>
    <clipPath id="${id}-277"><circle cx="277" cy="192" r="35"/></clipPath><clipPath id="${id}-363"><circle cx="363" cy="192" r="35"/></clipPath>
    <clipPath id="${id}-b"><path d="M166 412V262q0-50 60-50h188q60 0 60 50v150z"/></clipPath>
    <clipPath id="${id}-f"><circle cx="320" cy="206" r="104"/></clipPath>
  </defs>
  <g stroke="${W}" stroke-width="3" stroke-linejoin="round" stroke-linecap="round" fill="${K}">
    <path d="M80 413h480" fill="none"/>
    <g clip-path="url(#${id}-b)"><rect x="160" y="205" width="320" height="210" fill="${W}"/>
      <rect x="160" y="243" width="320" height="76" stroke="none"/><rect x="160" y="352" width="320" height="42" stroke="none"/></g>
    <path d="M166 412V262q0-50 60-50h188q60 0 60 50v150" fill="none"/>
    <g class="head">
      <circle cx="212" cy="204" r="17"/><circle cx="428" cy="204" r="17"/>
      <circle cx="320" cy="206" r="104"/>
      <g clip-path="url(#${id}-f)"><circle class="glow" cx="320" cy="250" r="125" fill="url(#${id}-g)" stroke="none"/></g>
      <path d="M219 136a101 94 0 0 1 202 0z"/><path d="M207 138q113-22 226 0v38q-113-20-226 0z"/>
      <path d="M212 178l31 11M428 178l-31 11M311 182q9-6 18 0" fill="none"/>
      ${lens(277)}${lens(363)}
      <circle cx="320" cy="210" r="11" fill="${W}"/><ellipse cx="320" cy="255" rx="9" ry="7"/>
    </g>
    <path d="M150 410h340l62 66H88z"/><g stroke-width="2">${keys()}</g>
    <g class="hand"><ellipse cx="238" cy="318" rx="51" ry="25" transform="rotate(-8 238 318)"/>
      <path d="M190 330q8-20 48-20 44 0 52 40l-14 38q-48 8-86-10z"/>
      <g>${finger(172, 350, 26, 44, 48)}${finger(196, 356, 26, 46, 30)}${finger(222, 360, 26, 46, 16)}${finger(248, 358, 26, 44, 4)}</g>
      <rect x="270" y="350" width="25" height="44" rx="12" transform="rotate(-38 282 352)"/></g>
    <g class="hand r"><ellipse cx="412" cy="318" rx="55" ry="26" transform="rotate(7 412 318)"/>
      <path d="M358 352q6-42 54-42 50 0 56 44l-10 34q-50 14-94 0z"/>
      <rect x="342" y="350" width="25" height="46" rx="12" transform="rotate(38 354 352)"/>
      <g>${finger(362, 362, 26, 56, 6)}${finger(388, 366, 27, 60, 1)}${finger(415, 366, 27, 58, -5)}${finger(442, 358, 25, 52, -13)}</g></g>
  </g></svg>`;
}

export async function mountHackers() {
  const spots = [...document.querySelectorAll('.hacker')];
  spots.forEach((el, i) => { el.innerHTML = draw(i ? '#7ed957' : '#4fc3f7'); });
  try {
    const res = await fetch('/hacker.gif', { method: 'HEAD' });
    if (res.ok) spots.forEach((el) => { const img = new Image(); img.alt = 'Animated character typing'; img.src = '/hacker.gif'; el.replaceChildren(img); });
  } catch { /* keep the drawn version */ }
}
