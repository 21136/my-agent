import type { ProjectWorkerProgressSnapshot } from './project-worker-progress';
import type { ProcessToolCard } from '../activity-state';

type Phase = 'idle' | 'reply' | 'stopping' | 'approval' | 'thinking' | 'evolve' | 'dispatch' | 'web' | 'search' | 'test' | 'read' | 'code' | 'tool' | 'parallel' | 'failed';

export type WorkSignal = {
  sessionId?: string;
  runId?: string;
  turnKey?: string;
  finish?: string | null;
  batch?: ProjectWorkerProgressSnapshot | null;
  working: boolean;
  replying?: boolean;
  approval: boolean;
  stopping: boolean;
  tools: ProcessToolCard[];
  startedAt: number;
};

const labels: Record<Phase, string> = {
  idle: '', reply: '正在回复', stopping: '正在停止', approval: '等待你确认', thinking: '正在思考',
  evolve: '自我进化实验', dispatch: '调度工作区', web: '正在联网检索', search: '正在搜索',
  test: '正在验证', read: '正在读取', code: '正在编辑', tool: '正在执行工具',
  parallel: '多线并行中', failed: '执行遇到问题',
};
const icons: Record<Phase, string> = {
  idle: '', reply: '✎', stopping: 'Ⅱ', approval: '◇', thinking: '✦', evolve: '✧', dispatch: '⟡',
  web: '◎', search: '⌕', test: '◌', read: '▤', code: '‹/›', tool: '⚙', parallel: '✧', failed: '!',
};

function effectiveToolName(tool: string, summary = ''): string {
  const raw = tool.trim().toLowerCase();
  if (raw === 'run_evolved' || raw === 'evolved') {
    const inner = summary.trim().match(/^([a-z][\w]*)\s*:/i)?.[1]?.toLowerCase();
    return inner && /^(?:create|write|read|patch|append|copy|move|run|git|search|host|verify|test)/.test(inner) ? inner : raw;
  }
  return raw;
}

const TOOL_NAMES: Record<string, string> = {
  create_directory: '创建文件夹', create_file: '创建文件', command: '运行命令',
  read_file:'读取文件', read_utf8_text:'读取文件', host_read:'读取托管文件',
  write_file:'写入文件', write_text:'写入文件', write_utf8_text:'写入文件', append_text:'追加文件内容',
  patch_file:'修改文件', write_evolve:'写入实验文件', copy_move:'复制或移动文件', move_to_trash:'移入回收站',
  grep:'搜索内容', glob_file_search:'查找文件', list_dir:'列出目录', codebase_search:'搜索代码',
  run_project_tests:'运行项目测试', run_quality:'运行质量检查', verify_local_web:'验证本地页面',
  web_search:'搜索网页', fetch_url:'获取网页', run_command:'运行命令', run_python:'运行 Python',
};

function phaseForTool(tool: string): Phase {
  const name = tool.toLowerCase();
  // run_evolved is a wrapper, not evidence of an evolution task. Only an
  // explicitly resolved evolution action gets that special phase.
  return /^(?:self_evolution|evolution|evolve_project|write_evolve)$/.test(name) ? 'evolve' : /dispatch|worker/.test(name) ? 'dispatch'
    : /web_search|search_web|fetch_url|web_fetch/.test(name) ? 'web' : /search|grep|find/.test(name) ? 'search'
    : /test|verify|check_/.test(name) ? 'test' : /read|list|view/.test(name) ? 'read'
    : /create|edit|patch|write/.test(name) ? 'code' : 'tool';
}


export function verifiedTestOutcome(tools: readonly ProcessToolCard[]): 'passed' | 'failed' | 'unknown' | '' {
  const latest = [...tools].reverse().find(tool => effectiveToolName(tool.tool, tool.summary) === 'run_project_tests');
  if (!latest) return '';
  if (latest.status === 'fail') return 'failed';
  if (latest.status !== 'ok') return 'unknown';
  const receipt = latest.endSummary?.trim() ?? '';
  // Green is reserved for an explicit success receipt, never tool name/status alone.
  return /(?:\b(?:passed|success(?:ful)?|exit_code=0,\s*expected_exit_code=0)\b|测试通过|全部通过|验证通过)/i.test(receipt)
    ? 'passed' : 'unknown';
}

export function projectSignal(signal: WorkSignal) {
  const running = signal.tools.filter(t => t.status === 'running');
  const failed = signal.tools.filter(t => t.status === 'fail');
  const active = running.at(-1);
  const tool = active ? effectiveToolName(active.tool, active.summary) : '';
  const action: Phase = signal.stopping ? 'stopping' : signal.approval ? 'approval'
    : !signal.working ? 'idle' : signal.replying && !running.length ? 'reply'
    : failed.length && !running.length && signal.tools.at(-1)?.status === 'fail' ? 'failed'
    : running.length > 1 ? 'parallel'
    : !running.length && verifiedTestOutcome(signal.tools) === 'passed' ? 'test'
    : !tool ? 'thinking' : phaseForTool(tool);
  const file = active?.path?.split(/[\\/]/).pop();
  const detail = action === 'approval' ? '请查看授权内容' : action === 'stopping' ? '等待停止回执'
    : action === 'failed' ? `${failed.length} 项操作失败，请展开详情查看`
    : action === 'idle' || action === 'reply' ? '' : running.length > 1 ? `${running.length} 个工具并行中`
    : file || (active ? TOOL_NAMES[tool] ?? '正在执行工具操作' : signal.tools.length ? `已记录 ${signal.tools.length} 项工具活动` : '等待模型回复');
  return {
    action, label: labels[action], detail, tool: active?.tool ?? '',
    counts: { running: running.length, ok: signal.tools.filter(t => t.status === 'ok').length, failed: failed.length, note: signal.tools.filter(t => t.status === 'note').length, total: signal.tools.length },
    tools: signal.tools.map(t => ({
      callId: t.callId,
      name: effectiveToolName(t.tool, t.summary),
      status: t.status,
      // Raw wrapper summaries can contain commands or script bodies.
      detail: t.path?.split(/[\\/]/).pop() || t.progressText || '',
    })),
  } as const;
}

export function mountWorkBeacon(shell: HTMLElement, open: (button: HTMLElement) => void) {
  if (!['quiet', 'lively', 'rich', 'immersive'].includes(shell.dataset.showLevel ?? '')) shell.dataset.showLevel = 'rich';
  const main = shell.querySelector<HTMLElement>('.unified-main')!;
  const beacon = document.createElement('button');
  beacon.type = 'button';
  beacon.className = 'work-beacon';
  beacon.hidden = true;
  beacon.title = '查看工作过程';
  beacon.setAttribute('aria-label', '查看工作过程');
  beacon.innerHTML = `<span class="work-beacon-sheen" aria-hidden="true"></span>
    <span class="work-orbit" aria-hidden="true"><i class="orbit orbit-a"></i><i class="orbit orbit-b"></i><i class="orbit orbit-c"></i><b class="work-symbol"><i class="beacon-book"><i></i><i></i><i></i><i></i></i><i class="beacon-code"><i></i><i></i><i></i></i><i class="beacon-search"><i></i><i></i><i></i><i></i></i><i class="beacon-test"><i></i><i></i><i></i></i><i class="beacon-glyph"></i></b><em class="orbit-spark"></em></span>
    <span class="work-copy"><span class="work-eyebrow"><span class="rail-title">工作星轨</span> <span class="work-live-dot"></span></span><strong></strong><small></small><span class="work-counts" aria-label="工具统计"><span class="work-count work-count-running"></span><span class="work-count work-count-ok"></span><span class="work-count work-count-fail"></span><span class="work-count work-count-note"></span></span></span>
    <span class="work-runtime"><time></time><span class="work-count-total"></span></span>
    <span class="work-tool-nodes" aria-label="工具活动"></span>`;
  const label = beacon.querySelector('strong')!;
  const detail = beacon.querySelector('small')!;
  const clock = beacon.querySelector('time')!;
  const symbol = beacon.querySelector<HTMLElement>('.work-symbol')!;
  const badges = { running: beacon.querySelector<HTMLElement>('.work-count-running')!, ok: beacon.querySelector<HTMLElement>('.work-count-ok')!, fail: beacon.querySelector<HTMLElement>('.work-count-fail')!, note: beacon.querySelector<HTMLElement>('.work-count-note')! };
  const nodeById = new Map<string, HTMLElement>();
  const total = beacon.querySelector('.work-count-total')!;
  const nodes = beacon.querySelector('.work-tool-nodes')!;
  main.append(beacon);
  const composer = main.querySelector<HTMLElement>('#unified-composer');
  let compact = false, expanded = false;
  function layout() {
    const box = main.getBoundingClientRect();
    const space = Math.max(0, (composer?.getBoundingClientRect().left ?? box.left) - box.left - 10);
    compact = space < 220 || box.height < 500;
    if (!compact) expanded = false;
    beacon.style.setProperty('--rail-space', `${space}px`);
    beacon.classList.toggle('is-compact', compact && !expanded);
    beacon.classList.toggle('is-expanded', !compact || expanded);
    beacon.classList.toggle('is-floating', compact && expanded);
    beacon.title = compact && !expanded ? '展开工作星轨' : '查看完整工作记录';
    beacon.setAttribute('aria-label', `${beacon.title} · ${label.textContent}`);
  }
  const observer = new ResizeObserver(layout);
  observer.observe(main);
  if (composer) observer.observe(composer);
  const collapse = () => { if (expanded) { expanded = false; layout(); } };
  const outside = (e: Event) => { if (!beacon.contains(e.target as Node)) collapse(); };
  const key = (e: KeyboardEvent) => { if (e.key === 'Escape') collapse(); };
  document.addEventListener('pointerdown', outside);
  document.addEventListener('keydown', key);
  beacon.onclick = () => {
    if (compact && !expanded) { expanded = true; layout(); }
    else { collapse(); open(beacon); }
  };
  let previous: WorkSignal | undefined;
  let timeout: number | undefined;
  function reset() {
    window.clearTimeout(timeout);
    timeout = undefined;
    previous = undefined;
    expanded = false;
    beacon.hidden = true;
    beacon.classList.remove('is-summary');
  }
  let started = 0;
  function tick() {
    if (beacon.hidden || timeout !== undefined) return;
    const seconds = Math.max(0, Math.floor((Date.now() - started) / 1000));
    const text = started ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}` : '';
    if (clock.textContent !== text) clock.textContent = text;
  }
  return {
    update(signal: WorkSignal) {
      const view = projectSignal(signal);
      const ended = view.action === 'idle';
      shell.dataset.workPhase = view.action;
      const testOutcome = verifiedTestOutcome(signal.tools);
      if (testOutcome) shell.dataset.testResult = testOutcome;
      else delete shell.dataset.testResult;
      if (previous && (previous.sessionId !== signal.sessionId ||
          (previous.runId && signal.runId && previous.runId !== signal.runId) ||
          (previous.turnKey && signal.turnKey && previous.turnKey !== signal.turnKey))) reset();
      if (ended) {
        if (timeout !== undefined) return view;
        if (!previous || (!previous.tools.length && !previous.batch)) { reset(); return view; }
        timeout = window.setTimeout(reset, 4500);
      } else {
        if (timeout !== undefined) reset();
        previous = signal;
        started = signal.startedAt;
      }
      const batch = previous?.batch;
      const data = ended ? projectSignal(previous!) : view;
      const workers = batch?.workspaces.map(w => ({ callId:`workspace:${w.projectId}`, name:w.projectId,
        status: w.state === 'running' && !ended ? 'running' : 'note',
        detail: !w.attributionComplete ? '归属待确认' : w.state === 'returned' ? '已返回，未验收' : ended ? '结果待确认' : w.state === 'running' ? '执行中' : w.state === 'queued' ? '排队中' : '状态待确认',
      })) ?? [];
      beacon.hidden = false;
      beacon.classList.toggle('is-summary', ended);
      beacon.classList.toggle('is-simple', !batch && !data.tools.length && ['thinking','reply'].includes(view.action));
      beacon.querySelector('.rail-title')!.textContent = batch ? '协作星群' : '工作星轨';
      const parallel = batch && batch.returned < batch.total && !signal.approval && !signal.stopping && !ended;
      beacon.dataset.phase = parallel ? 'parallel' : view.action;
      label.textContent = ended ? signal.finish === 'cancelled' ? '本轮已停止' : /error|fail/.test(signal.finish ?? '') ? '本轮异常结束' : '本轮已结束'
        : parallel ? '工作区协作中' : view.label;
      detail.textContent = batch && (parallel || ended) ? `${batch.returned} / ${batch.total} 已返回` : ended ? (data.counts.running ? '部分结果待确认' : '') : view.detail;
      layout();
      symbol.dataset.kind = ['read'].includes(view.action) ? 'book' : ['code'].includes(view.action) ? 'code' : ['web','search','dispatch'].includes(view.action) ? 'search' : ['test'].includes(view.action) ? 'test' : 'glyph';
      symbol.querySelector('.beacon-glyph')!.textContent = ended ? '✧' : icons[view.action];
      for (const [key, name] of [['running','运行'],['ok','完成'],['fail','失败'],['note','待验证']] as const) {
        const badge = badges[key];
        const count = key === 'fail' ? data.counts.failed : data.counts[key];
        badge.textContent = `${name} ${count}`;
        badge.hidden = count === 0 || (ended && key === 'running');
      }
      total.textContent = data.counts.total ? `${data.counts.total} 次工具调用` : '';
      const recent = [...data.tools.slice(-(5 - Math.min(4, workers.length))).reverse(),
        ...workers.sort((a,b) => Number(b.status === 'running') - Number(a.status === 'running'))].slice(0,5);
      const liveIds = new Set(recent.map(item => item.callId));
      for (const [id, node] of nodeById) {
        if (!liveIds.has(id)) { node.remove(); nodeById.delete(id); }
      }
      for (const [index, item] of recent.entries()) {
        let node = nodeById.get(item.callId);
        if (!node) {
          node = document.createElement('span');
          node.className = 'work-tool-node';
          nodeById.set(item.callId, node);
          node.innerHTML = '<span class="rail-name"></span><small class="rail-detail"></small>';
        }
        if (nodes.children[index] !== node) nodes.insertBefore(node, nodes.children[index] ?? null);
        const status = ended && item.status === 'running' ? 'note' : item.status;
        node.className = `work-tool-node is-${status}`;
        node.style.setProperty('--node-order', String(index));
        const worker = item.callId.startsWith('workspace:');
        const safeCaption = TOOL_NAMES[item.name] ?? '执行工具操作';
        const state = ended && item.status === 'running' ? '待确认' : ({running:'执行中',ok:'完成',fail:'失败',note:'待验证'} as Record<string,string>)[status];
        const text = worker ? `${item.name} · ${item.detail}` : `${safeCaption} · ${state}`;
        node.title = worker ? `${item.name} · ${item.detail || state}` : `${safeCaption} · ${item.detail || state}`;
        node.querySelector('.rail-name')!.textContent = text;
        node.querySelector('.rail-detail')!.textContent = worker ? '返回不代表已验收' : item.detail || TOOL_NAMES[item.name] || '工具步骤';
      }
      tick();
      return view;
    },
    tick,
    dispose() { reset(); observer.disconnect(); document.removeEventListener('pointerdown', outside); document.removeEventListener('keydown', key); beacon.remove(); delete shell.dataset.workPhase; delete shell.dataset.testResult; },
  };
}
