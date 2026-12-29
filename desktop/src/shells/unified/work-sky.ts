// Decorative artwork only. Never interpolate tool output or model text into SVG.
export function workSkyMarkup() {
  const stars = Array.from({length: 12}, (_, i) =>
    `<i style="--angle:${i * 30}deg;--lag:${-i * .31}s">✦</i>`).join('');
  return `<div class="astral-wheel">
    <svg viewBox="-180 -180 360 360" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
      <g class="astral-dial">
        <circle r="143" stroke-dasharray="120 22 5 9 36 33"/>
        <circle r="137" stroke-dasharray=".6 8" stroke-width="3"/>
        <path d="M-9 -143 0 -158 9 -143 0 -128Z M-9 143 0 158 9 143 0 128Z" fill="currentColor"/>
        <path d="M-143 -10l10 10-10 10-10-10Z M143 -10l10 10-10 10-10-10Z"/>
      </g>
      <g class="astral-band"><circle r="121" opacity=".45"/><circle r="121" stroke-width="3" stroke-dasharray="58 322"/><circle cx="121" r="5" fill="white"/></g>
      <g class="astral-band astral-cross"><circle r="118" stroke-dasharray="3 6"/><circle cy="118" r="6" fill="currentColor"/></g>
      <g class="astral-sigil"><path d="M0 -108 94 54H-94Z M0 108 94 -54H-94Z"/><circle r="84"/></g>
    </svg>${stars}
  </div><div class="astral-sheet"><span></span><span></span><span></span><span></span></div>
  <div class="astral-code">&lt;/&gt;　✧<br>　{ … }<br>◇　[ ]<i class="code-flow" aria-hidden="true"></i></div>
  <div class="test-wave" aria-hidden="true"><i></i><i></i><i></i></div>
  <div class="completion-dust" aria-hidden="true">✦　·　✧　·　✦</div>
  <div class="astral-comet"></div><div class="astral-comet twin"></div>`;
}
