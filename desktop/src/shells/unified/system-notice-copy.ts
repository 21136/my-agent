/**
 * Plain-language polish for system-injected chat copy (notices, acks, auto labels).
 * Structured WS events stay unchanged; only user-visible strings pass through here.
 */

import { TOOL_DISPLAY_NAMES, builtinToolDisplayName } from "../../copy/tool-display";

/** Success acks the chat should not surface as notice bubbles or inline badges. */
const SILENT_SYSTEM_ACKS = new Set(["会话已保存"]);

const RAW_SESSION_ID = /\d{8}-[0-9a-f]{8}/gi;
const UUID_RE =
  /\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi;
const INTERNAL_KV_RE =
  /\b(?:run_id|session_id|project_id|request_id|reservation_id|worker_run_id|binding_id|item_id|requirement_id)\s*[:=]\s*\S+/gi;

const PREFIX_STRIP = /^\[(?:guard|Harness|内核|Terminal)\]\s*/i;

/** Model-only companion routing copy must never surface as chat notices. */
const SILENT_ORCHESTRATION_NOTICE =
  /^并行多项目编排[：:]/u;

/** Host automatic status / confirm routing — composer dock or status bar owns these. */
const SILENT_COMPANION_AUTOMATION_LINES: RegExp[] = [
  /^需要在当前小魔王空间确认/u,
  /^已在主界面创建项目\s+workspace\//u,
  /^\[Goal\]\s*多项目/u,
  /^多项目 worker 批次/u,
  /^正在为 \d+ 个项目准备 worker 派工/u,
  /^授权与写入确认只会在当前小魔王空间出现/u,
  /^忽略过期确认/u,
  /^另有一项授权确认/u,
  /^确认已过期，请以输入区下方的确认条为准/u,
];

const PHRASE_REWRITES: Array<[RegExp, string]> = [
  [/^本会话 workspace evolved 均已允许。$/u, "本会话扩展区写入均已放行。"],
  [/来源 Session/gi, "来源会话"],
  [/Session 来源/gi, "会话来源"],
  [/Session 项目/gi, "会话项目"],
  [/多项目来源 Session/gi, "多项目来源会话"],
  [/no active project session/gi, "请先打开项目"],
  [/content_workspace_path/g, "暂存区路径"],
  [/workspace\/_staging/g, "暂存区"],
];

const TOOL_PATTERN = Object.keys(TOOL_DISPLAY_NAMES)
  .sort((a, b) => b.length - a.length)
  .map((name) => name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
  .join("|");
const TOOL_TOKEN_RE = TOOL_PATTERN
  ? new RegExp(`\\b(${TOOL_PATTERN})\\b`, "gi")
  : null;

function collapseWs(text: string): string {
  return text
    .replace(/\s{2,}/g, " ")
    .replace(/\s+([；。，、])/g, "$1")
    .trim();
}

/** Returns null when the notice should be omitted entirely (silent ack). */
export function polishSystemNoticeText(
  text: string,
  opts?: { plainText?: boolean },
): string | null {
  let out = text.replace(/\r\n/g, "\n").trim();
  if (!out) return null;
  if (SILENT_SYSTEM_ACKS.has(out)) return null;
  if (SILENT_ORCHESTRATION_NOTICE.test(out)) return null;
  if (SILENT_COMPANION_AUTOMATION_LINES.some((pattern) => pattern.test(out))) return null;

  if (!opts?.plainText) {
    out = out.replace(PREFIX_STRIP, "");
    for (const [pattern, replacement] of PHRASE_REWRITES) {
      out = out.replace(pattern, replacement);
    }
    if (TOOL_TOKEN_RE) {
      out = out.replace(TOOL_TOKEN_RE, (token) => builtinToolDisplayName(token));
    }
    out = out.replace(RAW_SESSION_ID, "");
    out = out.replace(UUID_RE, "");
    out = out.replace(INTERNAL_KV_RE, "");
    out = collapseWs(out);
  }

  return out || null;
}

export function polishToolProgressText(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return trimmed;
  const split = trimmed.match(/^([a-z][\w]*)\s*[·•]\s*(.+)$/i);
  if (split) {
    return `${builtinToolDisplayName(split[1])} · ${split[2]}`;
  }
  return polishSystemNoticeText(trimmed) ?? trimmed;
}

export function workInstructionChatStatusLabel(
  state: string,
  deliveryStage?: string,
  reason?: string,
): string | null {
  switch (state) {
    case "sending":
      return "正在发送…";
    case "queued":
      return "已排队，等待处理";
    case "orchestration_dispatching":
      return "正在安排各项目…";
    case "orchestration_active":
      return "各项目施工中…";
    case "delivered":
      if (deliveryStage === "next_model_request_context") return null;
      return null;
    case "undelivered": {
      const detail = reason ? polishSystemNoticeText(reason) ?? reason : "";
      return detail ? `未送达：${detail}` : "未送达";
    }
    default:
      return "工作状态未确认";
  }
}

export function parallelChatDeliveryLabel(
  deliveryState: string,
  cancelRequested?: boolean,
): string | null {
  if (deliveryState === "pending") return "正在发送…";
  if (deliveryState === "delivered" && cancelRequested) return "正在取消…";
  if (deliveryState === "delivered" || deliveryState === "done") return null;
  if (deliveryState === "error") return "聊天未完成";
  return null;
}

export function parallelChatUserFootnote(deliveryState: string): string | null {
  if (deliveryState === "delivered" || deliveryState === "done" || deliveryState === "interrupted") return null;
  return "仅聊天，未进入工作安排";
}

export function toolPromptChatStatusLabel(
  state: string,
  reason?: string,
): string | null {
  switch (state) {
    case "waiting":
      return "工具等待你的输入";
    case "sending":
      return "正在提交…";
    case "accepted":
      return null;
    default: {
      const detail = reason ? polishSystemNoticeText(reason) ?? reason : "";
      return detail ? `未接受：${detail}` : "工具未接受输入";
    }
  }
}

const CJK_CHAR = /[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]/;
const ENGLISH_STATUS_TAIL =
  /\b(?:before proceeding|please wait|in progress)\b/i;
const ENGLISH_STATUS_LEAD =
  /^(?:Requesting|Verifying|Checking|Validating|Confirming|Waiting|Clarifying|Planning|Deciding|Investigating|Analyzing|Analysing|Exploring|Reviewing|Considering|Preparing|Gathering|Reading|Searching|Fetching|Assessing|Evaluating|Summarizing|Summarising|Drafting|Composing|Reflecting|Thinking|Examining|Identifying|Determining|Researching|Scanning|Parsing|Processing|Resolving|Selecting|Comparing|Refining|Adjusting|Continuing|Starting|Beginning|Looking|Working|Updating|Loading|Outlining|Mapping|Tracing|Tracking|Noting)\b/i;
const ENGLISH_STATUS_VERB = ENGLISH_STATUS_LEAD;

function latinLetterRatio(text: string): number {
  const letters = text.match(/[A-Za-z]/g)?.length ?? 0;
  return letters / Math.max(text.length, 1);
}

function hasCjk(text: string): boolean {
  return CJK_CHAR.test(text);
}

function peelStreamingBoldMarkup(core: string): string {
  return core.replace(/^\*{0,2}/, "").replace(/\*{0,2}$/, "").trim();
}

/** Status-class English with no Chinese yet (live assistant.delta buffer). */
export function isEnglishStatusStreamBuffer(text: string): boolean {
  const trimmed = text.trim();
  if (!trimmed || hasCjk(trimmed)) return false;
  if (isEnglishStatusFragment(trimmed)) return true;
  const peeled = peelStreamingBoldMarkup(trimmed);
  if (!peeled) return /^\*+$/.test(trimmed);
  if (isEnglishStatusFragment(peeled)) return true;
  if (ENGLISH_STATUS_VERB.test(peeled)) return true;
  if (ENGLISH_STATUS_TAIL.test(peeled)) return true;
  if (/\bbefore proceed/i.test(peeled)) return true;
  return false;
}

export function isEnglishStatusFragment(text: string): boolean {
  let core = text.trim();
  if (!core) return false;
  core = core.replace(/^\*\*|\*\*$/g, "").trim();
  if (hasCjk(core)) return false;
  if (latinLetterRatio(core) < 0.7) return false;
  if (ENGLISH_STATUS_TAIL.test(core)) return true;
  if (ENGLISH_STATUS_LEAD.test(core)) return true;
  if (
    core.length <= 200 &&
    /\b[A-Za-z]+ing\b/.test(core) &&
    latinLetterRatio(core) >= 0.75 &&
    !/[.!?]\s+[a-z]/.test(core)
  ) {
    return true;
  }
  return false;
}

/** Remove model-emitted English status preambles glued ahead of Chinese assistant text. */
export function stripCompanionAssistantStatusPreamble(text: string): string {
  const whole = text.replace(/\r\n/g, "\n");
  if (!whole.trim()) return text;

  let rest = whole;
  let changed = false;
  for (;;) {
    let step = false;

    const boldGlued = rest.match(/^\*\*([^*\n]+)\*\*(?=[\u4e00-\u9fff])/);
    if (boldGlued && isEnglishStatusFragment(boldGlued[1])) {
      rest = rest.slice(boldGlued[0].length);
      step = true;
    }

    if (!step) {
      const boldJson = rest.match(/^\*\*([^*\n]+)\*\*(?=[{\[])/);
      if (boldJson && isEnglishStatusFragment(boldJson[1])) {
        rest = rest.slice(boldJson[0].length);
        step = true;
      }
    }

    if (!step) {
      const boldLine = rest.match(/^\*\*([^*\n]+)\*\*(?:[ \t]*\n+)?/);
      if (boldLine && isEnglishStatusFragment(boldLine[1])) {
        const remainder = rest.slice(boldLine[0].length).trimStart();
        if (!remainder) {
          rest = "";
          step = true;
        } else if (hasCjk(remainder) || latinLetterRatio(remainder) <= 0.7) {
          rest = remainder;
          step = true;
        }
      }
    }

    if (!step) {
      const incompleteBold = rest.match(/^\*\*([^*\n]+)$/);
      if (
        incompleteBold &&
        (isEnglishStatusFragment(incompleteBold[1]) ||
          ENGLISH_STATUS_VERB.test(incompleteBold[1].trim()) ||
          /\bbefore proceed/i.test(incompleteBold[1]))
      ) {
        rest = "";
        step = true;
      }
    }

    if (!step) {
      const latinGlued = rest.match(/^([A-Za-z][^\n\u4e00-\u9fff]{8,200})(?=[\u4e00-\u9fff])/);
      if (latinGlued && isEnglishStatusFragment(latinGlued[1])) {
        rest = rest.slice(latinGlued[1].length);
        step = true;
      }
    }

    if (!step && rest.includes("\n")) {
      const newline = rest.indexOf("\n");
      const line = rest.slice(0, newline);
      const remainder = rest.slice(newline + 1).trimStart();
      if (isEnglishStatusFragment(line) && remainder && hasCjk(remainder)) {
        rest = remainder;
        step = true;
      }
    }

    if (!step) break;
    changed = true;
  }

  if (changed) {
    if (!rest.trim()) return "";
    if (!hasCjk(rest) && (isEnglishStatusStreamBuffer(rest) || /^[\s]*[{\[]/.test(rest))) {
      return "";
    }
    return rest;
  }
  if (!hasCjk(whole)) {
    if (isEnglishStatusStreamBuffer(whole)) return "";
    if (latinLetterRatio(whole) > 0.7) return text;
  }
  return text;
}

export function stripCompanionOrchestrationProse(text: string): string {
  const lines = stripCompanionAssistantStatusPreamble(text).replace(/\r\n/g, "\n").split("\n");
  const kept: string[] = [];
  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed) {
      if (kept.length && kept[kept.length - 1] !== "") kept.push("");
      continue;
    }
    if (polishSystemNoticeText(trimmed) === null && SILENT_COMPANION_AUTOMATION_LINES.some((p) => p.test(trimmed))) {
      continue;
    }
    kept.push(line);
  }
  return kept.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

export function isCompanionOrchestrationOnlyChatText(text: string): boolean {
  const stripped = stripCompanionOrchestrationProse(text);
  return !stripped.trim();
}

export function polishStatusBarNotice(text: string): string {
  const polished = polishSystemNoticeText(text);
  if (!polished) return "";
  return polished.length > 48 ? `${polished.slice(0, 48)}…` : polished;
}

/** Explicit delivery states; entering a request is not evidence that work was performed. */
export function projectWorkerFeedbackStatusText(
  state: "queued" | "in_worker_request" | "undelivered",
  projectName: string,
  reason?: string | null,
): string {
  const project = projectName.trim() || "指定项目";
  if (state === "queued") return `已将反馈排入「${project}」Worker 队列；尚未确认进入 Worker 请求。`;
  if (state === "in_worker_request") return `「${project}」Worker 已将反馈纳入请求上下文；这不代表已执行或完成修改。`;
  const detail = reason === "project_ambiguous" ? "项目目标不明确" : reason === "project_not_authorized_or_active" ? "项目未授权或 Worker 已不在运行" : "当前无法送达";
  return `「${project}」Worker 反馈未送达（${detail}）；没有转派到其他项目。`;
}
