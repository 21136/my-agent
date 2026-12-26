import type { ProcessToolCard } from '../activity-state';

export type WorkSignal = {
  working: boolean;
  replying?: boolean;
  approval: boolean;
  stopping: boolean;
  tools: ProcessToolCard[];
  startedAt: number;
};

// Use canonical tool names only. Never animate an inferred command or expose its arguments.
export function projectSignal(signal: WorkSignal) {
  const running = signal.tools.filter(t => t.status === 'running');
  const active = running.at(-1);
  const tool = active?.tool.toLowerCase() ?? '';
  const action = signal.stopping ? 'stopping' : signal.approval ? 'approval' : !signal.working ? 'idle'
    : !tool ? (signal.replying ? 'reply' : 'thinking') : /evol|experiment/.test(tool) ? 'evolve' : /dispatch|worker/.test(tool) ? 'dispatch'
    : /web_search|search_web|fetch_url|web_fetch/.test(tool) ? 'web' : /search|grep|find/.test(tool) ? 'search'
    : /test|verify|check_/.test(tool) ? 'test' : /read|list|view/.test(tool) ? 'read'
    : /edit|patch|write/.test(tool) ? 'code' : 'tool';
  const labels = { idle:'', reply:'正在回复', stopping:'正在停止', approval:'等待你确认', thinking:'正在思考', evolve:'自我进化实验',
    dispatch:'调度工作区', web:'正在联网检索', search:'正在搜索', test:'正在验证', read:'正在读取', code:'正在编辑', tool:'正在执行工具' };
  const file = active?.path?.split(/[\\/]/).pop();
  const detail = action === 'approval' ? '请查看授权内容' : action === 'stopping' ? '等待停止回执'
    : action === 'idle' || action === 'reply' ? '' : running.length > 1 ? `${running.length} 个工具并行中`
    : file || (active ? (active.summary.trim() || tool).slice(0,48) : signal.tools.length ? `已收到 ${signal.tools.length} 条工具记录` : '等待模型回复');
  return { action, label: labels[action], detail, tool: active?.tool ?? '' } as const;
}

export function mountWorkBeacon(shell: HTMLElement, open: (button: HTMLElement) => void) {
  const main = shell.querySelector<HTMLElement>('.unified-main')!;
  const beacon = document.createElement('button');
  beacon.type = 'button';
  beacon.className = 'work-beacon';
  beacon.hidden = true;
  beacon.title = '查看工作过程';
  beacon.innerHTML = `<span class="work-core" aria-hidden="true"><i></i><i></i><b></b></span>
    <span class="work-copy"><strong></strong><small></small></span><time></time>`;
  const label = beacon.querySelector('strong')!;
  const detail = beacon.querySelector('small')!;
  const clock = beacon.querySelector('time')!;
  const symbol = beacon.querySelector('b')!;
  const icons = { thinking:'✦', reply:'✎', approval:'◇', stopping:'Ⅱ', web:'◎', dispatch:'⟡', evolve:'✧', test:'◌', read:'▤', search:'⌕', code:'‹/›', tool:'⚙', idle:'' };
  beacon.onclick = () => open(beacon);
  main.append(beacon);
  let started = 0;
  function tick() {
    if (beacon.hidden) return;
    const seconds = Math.max(0, Math.floor((Date.now()-started)/1000));
    const text = started ? `${Math.floor(seconds/60)}:${String(seconds%60).padStart(2,'0')}` : '';
    if (clock.textContent !== text) clock.textContent = text;
  }
  return {
    update(signal: WorkSignal) {
      const view = projectSignal(signal);
      started = signal.startedAt;
      if (shell.dataset.workPhase !== view.action || detail.textContent !== view.detail) {
        shell.dataset.workPhase = view.action;
        beacon.hidden = view.action === 'idle';
        label.textContent = view.label;
        detail.textContent = view.detail;
        symbol.textContent = icons[view.action];
      }
      tick();
      return view;
    },
    tick,
    dispose() { beacon.remove(); delete shell.dataset.workPhase; },
  };
}
