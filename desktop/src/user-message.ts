import { escapeHtml } from "./shells/chat-state";

export type ParsedAttachment = {
  name: string;
  ref: string;
  meta: string;
};

export type ParsedUserMessage = {
  attachments: ParsedAttachment[];
  body: string;
};

const ATTACHMENT_LINE_RE = /^- (.+?) → (.+?) \((.+)\)$/;
const GOAL_STATUS_COMMAND_RE = /^\/goal\s+status:[0-9a-f]{32}$/i;
const GOAL_ABANDON_COMMAND_RE = /^\/goal\s+abandon:[0-9a-f]{32}$/i;

function historicalUserMessageText(text: string): string {
  const command = text.trim();
  if (GOAL_STATUS_COMMAND_RE.test(command)) return "查看任务进度";
  if (GOAL_ABANDON_COMMAND_RE.test(command)) return "放弃任务";
  return text;
}

export function parseUserMessage(text: string): ParsedUserMessage {
  const trimmed = text.trim();
  if (!trimmed.startsWith("[附件]")) {
    return { attachments: [], body: trimmed };
  }

  const lines = trimmed.split("\n");
  const attachments: ParsedAttachment[] = [];
  let index = 1;
  for (; index < lines.length; index += 1) {
    const line = lines[index]?.trim() ?? "";
    if (!line) {
      index += 1;
      break;
    }
    const match = ATTACHMENT_LINE_RE.exec(line);
    if (!match) {
      break;
    }
    attachments.push({ name: match[1], ref: match[2], meta: match[3] });
  }

  const body = lines.slice(index).join("\n").trim();
  return { attachments, body };
}

export function formatUserMessageHtml(text: string, renderBody: (source: string) => string = escapeHtml): string {
  const parsed = parseUserMessage(text);
  if (!parsed.attachments.length) {
    return renderBody(historicalUserMessageText(text));
  }

  const chips = parsed.attachments
    .map(
      (item) => `
        <span class="history-attachment-chip" title="${escapeHtml(item.ref)}">
          <span class="history-attachment-name">${escapeHtml(item.name)}</span>
          <span class="history-attachment-meta">${escapeHtml(item.meta)}</span>
        </span>`,
    )
    .join("");

  const bodyText = historicalUserMessageText(parsed.body);
  const body = bodyText ? `<div class="history-user-body">${renderBody(bodyText)}</div>` : "";
  return `<div class="history-attachments">${chips}</div>${body}`;
}

export function userMessagePreview(text: string): string {
  const parsed = parseUserMessage(text);
  if (!parsed.attachments.length) {
    return text;
  }
  const names = parsed.attachments.map((item) => item.name).join(", ");
  if (parsed.body) {
    return `${parsed.body} [${names}]`;
  }
  return `[${names}]`;
}
