import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const css = readFileSync(new URL('../src/shells/unified/unified.css', import.meta.url), 'utf8');

function cssBlock(selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = css.match(new RegExp(`${escaped}\\s*\\{([^{}]*)\\}`));
  assert.ok(match, `expected CSS rule for ${selector}`);
  return match[1];
}

test('full-page tool and current-work hosts share a one-shot opacity-only entrance', () => {
  const tool = cssBlock('.unified-shell.is-tool-fullpage .unified-tool-region');
  const currentWork = cssBlock('.unified-shell.is-current-work-overlay #unified-current-work');
  const sharedMotion = css.match(/\.unified-shell\s*\{([^{}]*--unified-panel-appear:[^{}]*)\}/)?.[1] ?? '';

  assert.match(tool, /animation:\s*var\(--unified-panel-appear\)/);
  assert.match(currentWork, /animation:\s*var\(--unified-panel-appear\)/);
  assert.match(sharedMotion, /--unified-panel-appear:\s*unified-panel-appear 180ms ease-out both/);

  const keyframes = css.match(/@keyframes\s+unified-panel-appear\s*\{([\s\S]*?)\n\}/)?.[1] ?? '';
  assert.ok(keyframes, 'expected the shared panel appearance keyframes');
  assert.match(keyframes, /opacity\s*:/);
  assert.doesNotMatch(keyframes, /(?:transform|filter|height|width|margin|padding)\s*:/i);
});

test('reduced motion disables unified-shell animation, transition and smooth scrolling', () => {
  const reducedMotion = css.match(/@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*?)\n\}/g)?.join('\n') ?? '';
  assert.match(reducedMotion, /\.unified-shell\s*,\s*\.unified-shell\s+\*/);
  assert.match(reducedMotion, /animation:\s*none\s*!important/i);
  assert.match(reducedMotion, /transition:\s*none\s*!important/i);
  assert.match(reducedMotion, /scroll-behavior:\s*auto\s*!important/i);

  // Preserve the static severity colors; motion suppression must not erase status meaning.
  assert.match(css, /\.sidebar-degrade-dot\.is-l2\s*\{[^}]*background:\s*#d4a000/i);
  assert.match(css, /\.sidebar-degrade-dot\.is-l3\s*\{[^}]*background:\s*#dc2626/i);
});
