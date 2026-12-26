import { workerActivityFields, type ProjectWorkerActivityEvent } from "../../api/chat-contract.generated.ts";
export type { ProjectWorkerActivityEvent } from "../../api/chat-contract.generated.ts";

export const PROJECT_WORKER_PROGRESS_TTL_MS = 12_000;

export interface ProjectWorkerProgressContext {
  sessionId: string;
  runId: string;
  executionState: string;
  turnActive: boolean;
}

type ProgressPhase = ProjectWorkerActivityEvent["phase"];

export interface ProjectWorkspaceProgress {
  projectId: string;
  started: number;
  returned: number;
  state: "queued" | "running" | "returned" | "unknown";
  acceptance: "not_provided";
  attributionComplete: boolean;
}

export interface ProjectWorkerProgressSnapshot {
  batchSeq: number;
  total: number;
  started: number;
  returned: number;
  workspaces: ProjectWorkspaceProgress[];
}
const SAFE_PROJECT_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/;
const ALLOWED_FIELDS = new Set<string>(workerActivityFields);

function activeContext(context: ProjectWorkerProgressContext): boolean {
  return Boolean(context.sessionId && context.runId && context.turnActive) && context.executionState === "running";
}

function validatedEvent(value: unknown, context: ProjectWorkerProgressContext): {
  phase: ProgressPhase; projectId: string; batchSeq: number; started: number; returned: number; total: number;
} | null {
  if (!value || typeof value !== "object" || Array.isArray(value) || !activeContext(context)) return null;
  const event = value as Record<string, unknown>;
  if (Object.keys(event).some(key => !ALLOWED_FIELDS.has(key))
      || event.type !== "activity.update" || event.run_id !== context.runId
      || event.session_id !== context.sessionId || event.activity_source !== "project_workers"
      || (event.phase !== "started" && event.phase !== "returned")
      || typeof event.project_id !== "string"
      || !(SAFE_PROJECT_ID.test(event.project_id) || event.project_id === "项目")
      || !Number.isSafeInteger(event.batch_seq) || (event.batch_seq as number) < 1
      || !Number.isSafeInteger(event.started) || !Number.isSafeInteger(event.returned)
      || !Number.isSafeInteger(event.total) || typeof event.text !== "string") return null;
  const started = event.started as number, returned = event.returned as number, total = event.total as number;
  if (total < 1 || total > 10_000 || started < 1 || started > total || returned < 0 || returned > started) return null;
  if (event.phase === "returned" && returned < 1) return null;
  return { phase: event.phase, projectId: event.project_id, batchSeq: event.batch_seq as number, started, returned, total };
}

/** A run/session-bound, bounded status snapshot; never persists or appends a chat block. */
export class ProjectWorkerProgressStatus {
  private sessionId = "";
  private runId = "";
  private batchSeq = 0;
  private started = 0;
  private returned = 0;
  private total = 0;
  private text = "";
  private workspaces = new Map<string, { started: number; returned: number; attributionComplete: boolean }>();
  private expiresAt = 0;
  private readonly ttlMs: number;

  constructor(ttlMs = PROJECT_WORKER_PROGRESS_TTL_MS) { this.ttlMs = ttlMs; }

  accept(value: unknown, context: ProjectWorkerProgressContext, nowMs = Date.now()): string | null {
    const event = validatedEvent(value, context);
    if (!event) return null;
    const sameRun = this.sessionId === context.sessionId && this.runId === context.runId;
    if (sameRun && event.batchSeq < this.batchSeq) return null;
    const sameBatch = sameRun && event.batchSeq === this.batchSeq;
    const previousStarted = sameBatch ? this.started : 0;
    const previousReturned = sameBatch ? this.returned : 0;
    if ((sameBatch && event.total !== this.total) || event.started < previousStarted || event.returned < previousReturned) return null;
    const startedDelta = event.started - previousStarted;
    const returnedDelta = event.returned - previousReturned;
    const phaseDelta = event.phase === "started" ? startedDelta : returnedDelta;
    const otherDelta = event.phase === "started" ? returnedDelta : startedDelta;
    if (phaseDelta < 1) return null;

    if (!sameBatch) this.workspaces.clear();
    // Aggregate counters are authoritative, but a jump can include events for
    // other workspaces. Never charge that delta to the project on the latest event.
    const attributionIsExact = phaseDelta === 1 && otherDelta === 0;
    if (!attributionIsExact) {
      for (const counts of this.workspaces.values()) counts.attributionComplete = false;
      const uncertain = this.workspaces.get(event.projectId) ?? { started: 0, returned: 0, attributionComplete: false };
      uncertain.attributionComplete = false;
      this.workspaces.set(event.projectId, uncertain);
    } else {
      const workspace = this.workspaces.get(event.projectId) ?? { started: 0, returned: 0, attributionComplete: true };
      if (event.phase === "started") workspace.started += 1;
      else workspace.returned += 1;
      if (workspace.returned > workspace.started) workspace.attributionComplete = false;
      this.workspaces.set(event.projectId, workspace);
    }
    this.sessionId = context.sessionId;
    this.runId = context.runId;
    this.batchSeq = event.batchSeq;
    this.started = event.started;
    this.returned = event.returned;
    this.total = event.total;
    const projectLabel = event.projectId === "项目" ? "某项目" : "项目 " + event.projectId;
    const label = event.phase === "started" ? "已启动" : "已返回";
    this.text = `${projectLabel} ${label} · 批次已启动 ${event.started}/${event.total}，已返回 ${event.returned}/${event.total}；验收：未提供`;
    this.expiresAt = nowMs + this.ttlMs;
    return this.text;
  }

  current(context: ProjectWorkerProgressContext, nowMs = Date.now()): string | null {
    if (!activeContext(context) || context.sessionId !== this.sessionId || context.runId !== this.runId || nowMs >= this.expiresAt) {
      this.clear();
      return null;
    }
    return this.text || null;
  }

  snapshot(context: ProjectWorkerProgressContext): ProjectWorkerProgressSnapshot | null {
    if (!activeContext(context) || !this.text || !this.sessionId || context.sessionId !== this.sessionId || context.runId !== this.runId) return null;
    return {
      batchSeq: this.batchSeq,
      total: this.total,
      started: this.started,
      returned: this.returned,
      workspaces: [...this.workspaces.entries()].map(([projectId, counts]) => ({
        projectId,
        ...counts,
        state: !counts.attributionComplete ? "unknown" : counts.returned === counts.started && counts.started > 0 ? "returned" : counts.started > 0 ? "running" : "queued",
        acceptance: "not_provided",
        attributionComplete: counts.attributionComplete,
      })),
    };
  }

  clear(): void {
    // Retain the run/batch watermark after visual clearing or TTL expiry so
    // an older delayed snapshot cannot resurrect a previous batch.
    this.text = "";
    this.workspaces.clear();
    this.expiresAt = 0;
  }
}
