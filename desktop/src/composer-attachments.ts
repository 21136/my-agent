import type { AgentWsClient, CompanionWorldContextPayload } from "./api/ws";
import type { FileDropHandle, StagedFile } from "./file-drop";
import type { ChatSession } from "./shells/chat-state";
import { userMessagePreview } from "./user-message";

export type ComposerAttachmentWire = {
  fileDrop: FileDropHandle;
  syncSendEnabled: () => void;
  sendCurrentMessage: () => void;
};

export function wireComposerAttachments(options: {
  input: HTMLTextAreaElement;
  sendBtn: HTMLButtonElement;
  client: AgentWsClient;
  chat: ChatSession;
  fileDrop: FileDropHandle;
  onStatus?: (text: string) => void;
  beforeSend?: () => void;
  onSent?: (dispatch: { requestId: string; sessionId: string | null }) => void;
  /** Extra gate (e.g. workbench empty state requires a project). */
  allowSend?: () => boolean;
  /** Optional per-send extras (active doc context, etc.). */
  messageOpts?: () => {
    forceAgent?: boolean;
    activeDoc?: string;
    activeDocSelection?: string;
    turnMode?: "agent" | "ask";
    companionWorldContext?: CompanionWorldContextPayload;
  } | undefined;
}): ComposerAttachmentWire {
  const { input, sendBtn, client, chat, fileDrop, onStatus, beforeSend, onSent, allowSend, messageOpts } = options;

  function canSend(): boolean {
    if (allowSend && !allowSend()) return false;
    if (chat.isWorking()) return false;
    const text = input.value.trim();
    return Boolean(text) || fileDrop.getAttachments().length > 0;
  }

  function syncSendEnabled(): void {
    if (!input.disabled) {
      sendBtn.disabled = !canSend();
    }
  }

  function sendCurrentMessage(): void {
    const text = input.value.trim();
    const attachments = fileDrop.getAttachments();
    const attachmentIds = attachments.map((item) => item.id);
    if ((!text && !attachmentIds.length) || chat.model.confirmPending || chat.isWorking()) return;
    if (allowSend && !allowSend()) {
      onStatus?.("请先选择或新建项目");
      return;
    }
    let dispatch: { requestId: string; sessionId: string | null };
    try {
      beforeSend?.();
      dispatch = client.sendMessage(
        text,
        attachmentIds.length ? attachmentIds : undefined,
        messageOpts?.(),
      );
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      onStatus?.(`发送失败：${message}`);
      syncSendEnabled();
      return;
    }

    onSent?.(dispatch);
    input.value = "";
    input.style.height = "";
    fileDrop.clearAttachments();
    chat.pushUserMessage(
      attachmentIds.length ? composeDisplayMessage(text, attachments) : text,
      {
        requestId: dispatch.requestId,
        sessionId: dispatch.sessionId,
        receiptEligible: true,
        hasAttachments: attachmentIds.length > 0,
      },
    );
    syncSendEnabled();
  }

  input.addEventListener("input", syncSendEnabled);

  return { fileDrop, syncSendEnabled, sendCurrentMessage };
}

function composeDisplayMessage(
  text: string,
  attachments: StagedFile[],
): string {
  if (!attachments.length) {
    return text;
  }
  const lines = ["[附件]"];
  for (const item of attachments) {
    const size =
      item.size < 1024
        ? `${item.size} B`
        : item.size < 1024 * 1024
          ? `${(item.size / 1024).toFixed(1)} KB`
          : `${(item.size / (1024 * 1024)).toFixed(1)} MB`;
    const hint = item.image_input
      ? `${item.mime}；可识图`
      : item.readable_text
        ? item.mime
        : `${item.mime}；不可直接 read_file`;
    lines.push(`- ${item.name} → ${item.ref} (${size}, ${hint})`);
  }
  if (text.trim()) {
    return `${lines.join("\n")}\n\n${text.trim()}`;
  }
  return `${lines.join("\n")}\n\n[用户附带了 ${attachments.length} 个文件]`;
}

export { userMessagePreview };
