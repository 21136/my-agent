import './star-scene.css';
import { workSkyMarkup } from './work-sky';
import { mountLakeVideo } from './lake-video';
import './star-chat.css';

// Local decoration only: never infer progress from message text or replayed turns.
export function bindStarScene(shell: HTMLElement) {
  const main = shell.querySelector<HTMLElement>('.unified-main')!;
  const lakeVideo = mountLakeVideo(shell, main);
  const sky = document.createElement('div');
  sky.className = 'star-scene';
  sky.setAttribute('aria-hidden', 'true');
  const stage = document.createElement('div');
  stage.className = 'work-sky';
  stage.setAttribute('aria-hidden', 'true');
  stage.innerHTML = workSkyMarkup();
  main.append(sky, stage);
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  let timer = 0;

  let lastTrail = 0;
  let density = 0;
  let lastFinish = '';
  const refresh = () => {
    const level = document.documentElement.dataset.starFx;
    const paused = document.hidden || motion.matches || shell.dataset.mainFocus !== 'chat';
    shell.dataset.showPaused = String(paused);
    shell.dataset.showLevel = level === 'high' ? 'immersive' : level === 'medium' ? 'rich' : level === 'low' ? 'lively' : 'quiet';
    const count = paused ? 0
      : level === 'high' ? 40 : level === 'medium' ? 24 : level === 'low' ? 8 : 0;
    if (count === density) return;
    density = count;
    sky.replaceChildren();
    for (let i = 0; i < count; i++) {
      const mote = document.createElement('i');
      const kind = ['petal', 'spark', 'glint', 'spark'][i % 4];
      const depth = i % 9 < 4 ? 'far' : i % 9 < 7 ? 'mid' : 'near';
      mote.className = `${kind} star-depth-${depth}${kind === 'spark' && i % 8 === 3 ? ' spark--large' : ''}`;
      mote.style.left = `${Math.random() * (kind === 'glint' ? 74 : 100)}%`;
      mote.style.top = `${kind === 'glint' ? 60 + Math.random() * 7 : Math.random() * 100}%`;
      mote.style.animationDelay = `${-Math.random() * 30}s`;
      const speed = (depth === 'far' ? 30 : depth === 'near' ? 15 : 22) + Math.random() * (depth === 'far' ? 18 : 12);
      mote.style.setProperty('--speed', `${speed}s`);
      mote.style.setProperty('--depth-scale', depth === 'far' ? '.62' : depth === 'near' ? '1.18' : '.88');
      mote.style.setProperty('--sway-a', `${(Math.random() - .5) * (depth === 'near' ? 24 : 46)}vw`);
      mote.style.setProperty('--sway-b', `${(Math.random() - .5) * 56}vw`);
      mote.style.setProperty('--sway-c', `${(Math.random() - .5) * 36}vw`);
      mote.style.setProperty('--drift-x', `${(Math.random() - .5) * 60}vw`);
      const spin = (Math.random() < .5 ? -1 : 1) * (280 + Math.random() * 560);
      mote.style.setProperty('--spin-1', `${spin * .16}deg`);
      mote.style.setProperty('--spin-2', `${spin * .43}deg`);
      mote.style.setProperty('--spin-3', `${spin * .72}deg`);
      mote.style.setProperty('--spin', `${spin}deg`);
      sky.append(mote);
    }
  };
  const observer = new MutationObserver(refresh);
  observer.observe(document.documentElement, { attributeFilter: ['data-star-fx'] });
  observer.observe(shell, { attributeFilter: ['data-main-focus'] });
  motion.addEventListener('change', refresh);
  document.addEventListener('visibilitychange', refresh);
  refresh();

  function burst(x: number, y: number, count: number, rise = false) {
    if (!density) return;
    for (let i = 0; i < count && sky.childElementCount < density + 30; i++) {
      const star = document.createElement('b');
      star.textContent = '✦';
      star.style.left = `${x}px`;
      star.style.top = `${y}px`;
      sky.append(star);
      const angle = Math.PI * 2 * i / count;
      const dx = rise ? -Math.random() * 130 : Math.cos(angle) * (count === 1 ? 10 : 58);
      const dy = rise ? -80 - Math.random() * 120 : Math.sin(angle) * 58 - 12;
      star.animate([{ transform: 'scale(1)' }, { transform: `translate(${dx}px,${dy}px) rotate(135deg) scale(.2)`, opacity: 0 }],
        { duration: rise ? 890 : 650, easing: 'ease-out' }).onfinish = () => star.remove();
    }
  }
  function pointer(e: PointerEvent) {
    if (!density || !e.isPrimary) return;
    const click = e.type === 'pointerdown';
    if (!click && (density < 20 || e.buttons || e.timeStamp - lastTrail < (density > 40 ? 48 : 95))) return;
    lastTrail = e.timeStamp;
    const box = sky.getBoundingClientRect();
    burst(e.clientX - box.left, e.clientY - box.top, click ? 7 : 1);
  }
  main.addEventListener('pointermove', pointer);
  main.addEventListener('pointerdown', pointer);
  shell.dataset.starState = 'idle';
  return {
    sync(working: boolean, approval: boolean) {
      if (timer && !working && !approval) return;
      window.clearTimeout(timer);
      timer = 0;
      const phase = shell.dataset.workPhase;
      shell.dataset.starState = approval ? 'approval' : !working ? 'idle'
        : phase === 'thinking' ? 'thinking'
        : phase === 'test' && shell.dataset.testResult === 'passed' ? 'test-passed'
        : phase === 'test' ? 'testing'
        : phase === 'code' ? 'coding'
        : phase === 'failed' ? 'error'
        : phase || 'working';
    },
    send() {
      if (!density) return;
      const element = shell.querySelector<HTMLElement>('#unified-chat .unified-turn-card:last-of-type .unified-turn-user');

      element?.animate([{ opacity: .45, translate: '0 8px' }, { opacity: 1, translate: '0 0' }],
        { duration: 260, easing: 'ease-out' });

      const button = shell.querySelector('#unified-send')!.getBoundingClientRect();
      const box = sky.getBoundingClientRect();
      burst(button.left - box.left, button.top - box.top, 12, true);
    },
    finish(reason: string) {
      window.clearTimeout(timer);
      lastFinish = reason;

      const state = /^(completed|success|done)$/.test(reason) ? 'done'
        : /error|fail|timeout|stream_incomplete/.test(reason) ? 'error'
        : /^(stop|cancelled|canceled|paused)$/.test(reason) ? 'stopped' : 'idle';
      shell.dataset.starState = state;
      if (state === 'done' && density) burst(sky.clientWidth * .81, sky.clientHeight * .47, 12);
      if (state === 'error') shell.dataset.starState = 'error';
      timer = window.setTimeout(() => { shell.dataset.starState = 'idle'; timer = 0; }, state === 'error' ? 2800 : 1200);
    },
    get lastFinishReason() { return lastFinish; },
    dispose() {
      window.clearTimeout(timer);
      observer.disconnect();
      motion.removeEventListener('change', refresh);
      document.removeEventListener('visibilitychange', refresh);
      main.removeEventListener('pointermove', pointer);
      main.removeEventListener('pointerdown', pointer);
      lakeVideo.dispose();
      sky.remove();
      stage.remove();
      delete shell.dataset.showLevel;
      delete shell.dataset.showPaused;
      delete shell.dataset.starState;
    },
  };
}
