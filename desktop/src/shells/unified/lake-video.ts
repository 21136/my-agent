import './lake-video.css';

type LakeVideoController = { refresh(): void; dispose(): void };

/** Owns one lazy, muted lake video. The existing main background remains the failure/static fallback. */
export function mountLakeVideo(shell: HTMLElement, main: HTMLElement): LakeVideoController {
  const layer = document.createElement('div');
  layer.className = 'lake-video';
  layer.setAttribute('aria-hidden', 'true');
  const video = document.createElement('video');
  video.className = 'lake-video__media';
  video.muted = true;
  video.defaultMuted = true;
  video.loop = true;
  video.playsInline = true;
  video.preload = 'none';
  video.tabIndex = -1;
  layer.append(video);
  // Keep the order stable: video below the star particles and work-sky decoration.
  main.prepend(layer);

  let disposed = false;
  let source = '';
  let generation = 0;
  let retries = 0;
  let lastTime = -1;
  let lastProgress = 0;
  let retryTimer = 0;
  let watchdog = 0;
  let enabled = false;
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const allowed = () => document.documentElement.dataset.lakeVideo === 'on' && shell.dataset.mainFocus === 'chat' && !document.hidden && !motion.matches;
  function stopTimers() {
    window.clearTimeout(retryTimer);
    window.clearInterval(watchdog);
    retryTimer = watchdog = 0;
  }
  function recover() {
    if (disposed || !enabled || !allowed() || retryTimer) return;
    ++generation;
    stopTimers();
    layer.removeAttribute('data-active');
    video.pause();
    if (retries >= 3) return; // Keep the static fallback until the next activation.
    const delay = 350 * 2 ** retries++;
    retryTimer = window.setTimeout(() => {
      retryTimer = 0;
      if (!disposed && enabled && allowed()) start(true);
    }, delay);
  }
  function start(reload: boolean) {
    const attempt = ++generation;
    stopTimers();
    if (reload) {
      layer.removeAttribute('data-active');
      video.pause();
      const url = new URL(source);
      if (retries) url.searchParams.set('retry', String(Date.now()));
      video.src = url.href;
      video.load();
    }
    lastTime = video.currentTime;
    lastProgress = performance.now();
    const started = lastProgress;
    watchdog = window.setInterval(() => {
      if (!allowed() || attempt !== generation) return;
      const now = performance.now();
      if (video.currentTime !== lastTime && !video.paused) {
        lastTime = video.currentTime;
        lastProgress = now;
        if (now - started > 5000) retries = 0;
      } else if (now - lastProgress > (video.readyState >= 2 ? 3000 : 8000)) recover();
    }, 1000);
    void video.play().catch(() => { if (attempt === generation) recover(); });
  }
  video.addEventListener('playing', () => {
    if (!disposed && enabled && allowed() && !video.paused && !retryTimer) layer.setAttribute('data-active', '');
  });
  video.addEventListener('error', () => { if (video.error) recover(); });
  const refresh = () => {
    if (disposed) return;
    if (!allowed()) {
      ++generation;
      enabled = false;
      stopTimers();
      layer.removeAttribute('data-active');
      video.pause();
      return;
    }
    const file = document.documentElement.dataset.theme === 'dark' ? 'night.webm' : 'day.webm';
    const next = new URL(`./pet-assets/lake/${file}?v=60fps-1`, document.baseURI).href;
    if (enabled && source === next) return;
    const reload = source !== next || !!video.error || retries > 0;
    source = next;
    enabled = true;
    retries = 0;
    start(reload);
  };
  const observer = new MutationObserver(refresh);
  observer.observe(shell, { attributes: true, attributeFilter: ['data-main-focus'] });
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'data-star-fx', 'data-lake-video'] });
  motion.addEventListener('change', refresh);
  document.addEventListener('visibilitychange', refresh);
  refresh();

  return {
    refresh,
    dispose() {
      if (disposed) return;
      disposed = true;
      ++generation;
      stopTimers();
      observer.disconnect();
      motion.removeEventListener('change', refresh);
      document.removeEventListener('visibilitychange', refresh);
      video.pause();
      video.removeAttribute('src');
      video.load();
      layer.remove();
    },
  };
}
