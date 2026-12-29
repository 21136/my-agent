import type { GoalStateEvent } from '../../api/ws';

export type TaskContext = {
  hasAnsweredGoal?: (title: string, id: string) => boolean;
  sessionId: string; busy: boolean; cancelling: boolean; confirming: boolean;
  allowed: boolean; agentMode: boolean; runId: string;
};
type Action = 'resume' | 'status' | 'abandon';
const stepLabels = { done: '已执行', failed: '失败或跳过', pending: '待核对', uncertain: '结果不明' };
const reasons: Record<string, string> = {
  process_restart: '应用重启中断了执行', budget_exhausted: '执行额度已用尽',
  budget_extended: '额度已调整', repair_exhausted: '返工次数已达上限', authorization_required: '需要授权',
};

export function taskView(goal: GoalStateEvent | null, ctx: TaskContext) {
  if (!goal || !ctx.sessionId || goal.session_id !== ctx.sessionId || !ctx.allowed ||
      !/^[a-zA-Z0-9_-]{1,96}$/.test(goal.goal_id) || goal.pause_reason === 'abandoned' ||
      goal.status === 'idle' || goal.status === 'done') return null;
  const active = goal.status === 'active';
  // Chat streaming and tool execution share the busy flag. Only the current
  // run can own live task controls, never a hydrated or dismissed reminder.
  const live = ctx.busy || ctx.confirming || ctx.cancelling;
  if (live && (!ctx.runId || goal.run_id !== ctx.runId)) return null;
  if (active && (goal.reply_only || (live && goal.awaiting_first_action))) return null;
  const stopped = goal.status === 'stopped';
  const paused = goal.status === 'paused';
  const steps = Array.isArray(goal.checkpoint_steps) ? goal.checkpoint_steps.slice(-8).filter(s =>
    s && Number.isSafeInteger(s.step) && s.step > 0 && typeof s.tool === 'string' && Object.hasOwn(stepLabels, s.status)) : [];
  // Earlier clients kept a no-tool reply active with a stale start hint.
  const answeredBeforeRestart = paused && goal.pause_reason === 'process_restart' && !!goal.goal_text
    && ctx.hasAnsweredGoal?.(goal.goal_text, goal.goal_id);
  if ((active || answeredBeforeRestart) && !ctx.confirming && !ctx.cancelling && !steps.length && !goal.multi_project_unverified
      && !goal.acceptance_command && goal.budgets?.tool_turns_used === 0 && goal.next_step === '开始执行') return null;
  const uncertain = steps.some(s => s.status === 'pending' || s.status === 'uncertain');
  // An open long-term goal alone does not mean a foreground task is pending.
  if (active && !live && !uncertain && !goal.multi_project_unverified && !goal.acceptance_command) return null;
  const label = active ? (ctx.cancelling ? '正在停止' : ctx.confirming ? '等待确认' : ctx.busy ? '正在执行' : '待验收或继续')
    : stopped ? '已停止' : paused ? '已暂停' : '执行失败';
  const actions: Action[] = [];
  const recoverable = stopped || (paused && ['process_restart', 'budget_extended', 'budget_exhausted', 'user_pause'].includes(goal.pause_reason ?? ''));
  if (!ctx.busy && !ctx.confirming && !ctx.cancelling && ctx.agentMode) {
    actions.push('status');
    if (recoverable && !uncertain && !goal.multi_project_unverified) actions.push('resume');
    if (stopped || paused) actions.push('abandon');
  }
  const canDismissReminder = !ctx.busy && !ctx.confirming && !ctx.cancelling
    && (stopped || paused || goal.status === 'failed' || active);
  const hint = goal.multi_project_unverified ? '工作区结果尚未验收，请先逐项核实。'
    : uncertain ? '有操作结果待核对，不会自动重试。'
    : !ctx.agentMode ? '切换到「动手」后可管理任务。'
    : active && !ctx.busy && goal.next_step === '开始执行' ? '当前没有正在运行的步骤。'
    : (paused && Object.hasOwn(reasons, goal.pause_reason ?? '') ? reasons[goal.pause_reason!] : goal.next_step);
  return { label, actions, hint, steps, canStop: active && ctx.busy && !!ctx.runId && !ctx.cancelling, attention: stopped || paused || goal.status === 'failed' || (active && !ctx.busy), canDismissReminder };
}

export function mountTaskStrip(el: HTMLElement, context: () => TaskContext,
    send: (command: string, sessionId: string, label: string) => void, stop: (pauseGoalId?: string) => void,
    escape: (text: string) => string) {
  let goal: GoalStateEvent | null = null;
  let pausePending = false;
  let expanded = false;
  let reminderDismissed = false;
  let reminderKey = '';
  let last = '';
  const titles = { status: '查看进度', resume: '核对并恢复', abandon: '放弃任务' };
  const reminderMemory = new Map<string, boolean>();
  const storageKey = (sessionId: string, goalId: string) =>
    `my-agent:task-reminder-dismissed:v1:${encodeURIComponent(sessionId)}:${encodeURIComponent(goalId)}`;
  function loadReminderState(key: string): boolean {
    if (!key) return false;
    try {
      const stored = window.localStorage.getItem(key);
      if (stored === '1') return true;
      if (stored === '0') return false;
    } catch { /* Storage may be disabled; keep an in-memory session fallback. */ }
    return reminderMemory.get(key) ?? false;
  }
  function saveReminderState(key: string, dismissed: boolean): void {
    if (!key) return;
    reminderMemory.set(key, dismissed);
    try { window.localStorage.setItem(key, dismissed ? '1' : '0'); }
    catch { /* The UI still works for this mount when persistent storage is unavailable. */ }
  }
  function compactRun() {
    const ctx = context();
    const view = taskView(goal, ctx);
    return !!(view?.canStop && !ctx.confirming && !goal?.multi_project_unverified && !goal?.acceptance_command
      && !view.steps.some(step => step.status === 'uncertain' || step.status === 'pending'));
  }
  function paint() {
    const ctx = context();
    if (!ctx.cancelling) pausePending = false;
    const view = taskView(goal, ctx);
    el.classList?.toggle('is-compact-run', compactRun());
    if (!view || !goal) {
      el.hidden = true;
      if (last) el.replaceChildren();
      last = '';
      return;
    }
    // Acknowledged reminders stay entirely out of the composer until explicitly
    // restored from a menu. Running, stopping and approval states always win.
    if (reminderDismissed && !ctx.busy && !ctx.confirming && !ctx.cancelling) {
      el.hidden = true;
      return;
    }
    const button = (action: string, label: string) => `<button type="button" data-task="${action}">${label}</button>`;
    const reminderAction = view.canDismissReminder ? button('dismiss-reminder', '关闭提醒') : '';
    const rows = view.steps.map(s => `<li><span>${s.step}. ${escape(s.tool)} ${escape(typeof s.file === 'string' ? s.file : '')}</span><b>${stepLabels[s.status]}</b></li>`).join('');
    const b = goal.budgets;
    const usage = b && [b.tool_turns_used,b.tool_turns_limit,b.repair_count].every(Number.isSafeInteger)
      ? `工具轮次 ${b.tool_turns_used} / ${b.tool_turns_limit} · 返工 ${b.repair_count} 次` : '';
    const live = ctx.busy || ctx.confirming || ctx.cancelling;
    const title = escape((goal.run_title?.trim() || (live ? '本轮任务' : goal.goal_text || '当前任务')).slice(0, 500));
    const html = `<div class="task-line"><button type="button" data-task="toggle" aria-expanded="${expanded}" aria-controls="task-evidence"><strong role="status">${pausePending && ctx.cancelling ? '正在暂停' : view.label}</strong><span title="${title}">${title}</span><i aria-hidden="true">${expanded ? '▴' : '▾'}</i></button>
      ${view.canStop ? button('pause', '暂停') + button('stop', '停止当前任务') : ''}${view.actions.map(a => button(a,titles[a])).join('')}${reminderAction}</div>
      <div id="task-evidence" ${expanded ? '' : 'hidden'}><small>${escape(String(view.hint || ''))} ${usage}</small>${rows ? `<ul aria-label="最近操作回执">${rows}</ul>` : ''}</div>`;
    if (last === html && !el.hidden) return;
    last = html;
    const focused = el.contains(document.activeElement) ? (document.activeElement as HTMLElement).dataset.task : null;
    el.hidden = false;
    el.classList.toggle('is-reminder-dismissed', reminderDismissed);
    el.dataset.reminderDismissed = reminderDismissed ? 'true' : 'false';
    el.innerHTML = html;
    if (focused) el.querySelector<HTMLButtonElement>(`[data-task="${focused}"]`)?.focus({preventScroll:true});
  }
  el.addEventListener('click', e => {
    const action = (e.target as Element).closest<HTMLButtonElement>('button[data-task]')?.dataset.task;
    const ctx = context();
    const view = taskView(goal, ctx);
    if (!goal || !view) return;
    if (action === 'toggle') { expanded = !expanded; paint(); return; }
    if (action === 'dismiss-reminder' && view.canDismissReminder) {
      reminderDismissed = true;
      expanded = false;
      saveReminderState(reminderKey, true);
      paint();
      return;
    }
    if (action === 'pause' && view.canStop) { pausePending = true; stop(goal.goal_id); paint(); return; }
    if (action === 'stop' && view.canStop) { stop(); paint(); return; }
    const key = view.actions.find(a => a === action);
    if (!key) return;
    if (key === 'abandon' && !window.confirm('放弃这个任务？执行记录会保留，不能再从此断点恢复。已执行的操作不会撤销。')) return;
    send(`/goal ${key}:${goal.goal_id}`, ctx.sessionId, titles[key]);
    paint();
  });
  return { paint, compactRun, pauseCurrent() {
    if (goal && compactRun()) { pausePending = true; stop(goal.goal_id); paint(); }
  }, isPaused: () => goal?.status === 'paused' && goal.pause_reason === 'user_pause',
    hasDismissedReminder: () => Boolean(reminderDismissed && taskView(goal, context())?.canDismissReminder),
    restoreReminder() {
      if (!reminderKey) return;
      reminderDismissed = false;
      saveReminderState(reminderKey, false);
      last = '';
      paint();
    },
    clear() { goal = null; expanded = false; reminderDismissed = false; reminderKey = ''; paint(); },
    accept(next: GoalStateEvent) {
      const ctx = context();
      if (!next.session_id || next.session_id !== ctx.sessionId || (next.run_id && ctx.runId && next.run_id !== ctx.runId)) return;
      const nextKey = storageKey(next.session_id, next.goal_id);
      if (reminderKey !== nextKey) {
        reminderKey = nextKey;
        reminderDismissed = loadReminderState(nextKey);
      }
      if (goal?.goal_id !== next.goal_id || goal.status !== next.status) expanded = !!taskView(next, context())?.attention && !reminderDismissed;
      goal = next;
      paint();
    } };
}
