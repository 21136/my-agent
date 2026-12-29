import type { AgentWsClient, ProjectDocItem, ServerEvent } from '../../api/ws';
import type { createLibrary } from './library';
import { independentDocNavigationBlocked, sortProjectDocs } from './doc-reading';

type ViewEvent = Extract<ServerEvent, {type: `project.doc.view.${string}`}>;
type ViewClient = Pick<AgentWsClient, 'authorizeProjectDocView' | 'listProjectDocView' | 'readProjectDocView' | 'writeProjectDocView' | 'closeProjectDocView'>;
type Hooks = {
  render(): void;
  enterReader(): void;
  getLibrary(): Pick<ReturnType<typeof createLibrary>, 'catalog' | 'read'>;
  isHome(): boolean;
  takePendingPath(): string;
};

/** Independent views have their own authorization and must never bind the chat session. */
export function createIndependentDocuments(client: ViewClient, hooks: Hooks) {
  const renderDocumentPane = hooks.render;
  type IndependentDocRequest = { operation: "authorize" | "list" | "read" | "write" | "close"; projectId: string; path?: string; content?: string };
  const independentDocView = {
    projectId: "", viewId: "", authorization: "idle" as "idle" | "authorizing" | "authorized" | "denied",
    authRequestId: "", activeReadRequestId: "", docs: [] as ProjectDocItem[], currentPath: "", currentContent: "", mtime: 0, hash: "",
    draft: "", view: "preview" as "preview" | "edit", dirty: false, saving: false, conflict: false,
    notice: "", leavePrompt: false, leaveNext: null as (() => void) | null,
    requests: new Map<string, IndependentDocRequest>(),
  };

  function independentRequest(operation: IndependentDocRequest["operation"], path?: string): string {
    const requestId = crypto.randomUUID();
    independentDocView.requests.set(requestId, { operation, projectId: independentDocView.projectId, ...(path ? { path } : {}) });
    return requestId;
  }

  function closeIndependentView(): void {
    const { projectId, viewId } = independentDocView;
    if (projectId && viewId) {
      const requestId = independentRequest("close");
      try { client.closeProjectDocView(requestId, projectId, viewId); } catch { independentDocView.requests.delete(requestId); }
    }
    independentDocView.viewId = "";
  }

  function authorizeIndependentProject(projectId: string): void {
    if (!projectId || projectId === independentDocView.projectId && independentDocView.authorization === "authorized") return;
    closeIndependentView();
    independentDocView.requests.clear();
    independentDocView.projectId = projectId;
    independentDocView.authorization = "authorizing";
    independentDocView.viewId = "";
    independentDocView.docs = [];
    independentDocView.currentPath = "";
    independentDocView.currentContent = "";
    independentDocView.draft = "";
    independentDocView.dirty = false;
    independentDocView.saving = false;
    independentDocView.conflict = false;
    independentDocView.notice = "正在请求后端确认文档访问权限…";
    const requestId = independentRequest("authorize");
    independentDocView.authRequestId = requestId;
    try { client.authorizeProjectDocView(requestId, projectId); }
    catch (error) {
      independentDocView.requests.delete(requestId);
      independentDocView.authorization = "denied";
      independentDocView.notice = `无法请求访问权限：${error instanceof Error ? error.message : String(error)}`;
    }
    renderDocumentPane();
  }

  function requestIndependentDocList(): void {
    if (!independentDocView.viewId) return;
    const requestId = independentRequest("list");
    client.listProjectDocView(requestId, independentDocView.projectId, independentDocView.viewId);
  }

  function openIndependentDocument(path: string): void {
    if (!path || !independentDocView.viewId) return;
    if (independentDocNavigationBlocked(independentDocView.saving)) { independentDocView.notice = "保存完成前不能切换文档，以免丢失正在提交的修改。"; renderDocumentPane(); return; }
    const open = () => {
      hooks.enterReader();
      independentDocView.currentPath = path;
      independentDocView.currentContent = "";
      independentDocView.draft = "";
      independentDocView.view = "preview";
      independentDocView.dirty = false;
      independentDocView.conflict = false;
      independentDocView.notice = "正在读取文档…";
      const requestId = independentRequest("read", path);
      independentDocView.activeReadRequestId = requestId;
      client.readProjectDocView(requestId, independentDocView.projectId, independentDocView.viewId, path);
      renderDocumentPane();
    };
    if (independentDocView.dirty) {
      independentDocView.leaveNext = open;
      independentDocView.leavePrompt = true;
      renderDocumentPane();
      return;
    }
    open();
  }

  function saveIndependentDocument(after?: () => void): void {
    const state = independentDocView;
    if (!state.viewId || !state.currentPath || state.saving || !state.dirty) return;
    const requestId = independentRequest("write", state.currentPath);
    const request = state.requests.get(requestId)!;
    request.content = state.draft;
    state.saving = true;
    state.notice = "正在保存文档…";
    if (after) state.leaveNext = after;
    try { client.writeProjectDocView(requestId, state.projectId, state.viewId, state.currentPath, state.draft, state.mtime, state.hash); }
    catch (error) { state.requests.delete(requestId); state.saving = false; state.notice = `保存失败：${error instanceof Error ? error.message : String(error)}`; }
    renderDocumentPane();
  }

  function finishIndependentLeave(discard: boolean): void {
    const state = independentDocView;
    if (discard) { state.draft = state.currentContent; state.dirty = false; }
    const next = state.leaveNext;
    state.leaveNext = null;
    state.leavePrompt = false;
    next?.();
    renderDocumentPane();
  }

  function receive(event: ViewEvent) {
    switch(event.type) {
      case "project.doc.view.authorized": {
        const request = independentDocView.requests.get(event.request_id);
        if (!request || request.operation !== "authorize" || request.projectId !== event.project_id
          || event.request_id !== independentDocView.authRequestId || independentDocView.projectId !== event.project_id) break;
        independentDocView.requests.delete(event.request_id);
        independentDocView.authorization = "authorized";
        independentDocView.viewId = event.view_id;
        independentDocView.notice = "";
        requestIndependentDocList();
        renderDocumentPane();
        break;
      }

      case "project.doc.view.list.done": {
        const request = independentDocView.requests.get(event.request_id);
        if (!request || request.operation !== "list" || request.projectId !== event.project_id
          || independentDocView.projectId !== event.project_id || (event.view_id && independentDocView.viewId !== event.view_id)) break;
        independentDocView.requests.delete(event.request_id);
        independentDocView.docs = event.docs;
        hooks.getLibrary().catalog(event.project_id,event.docs);
        if (hooks.isHome()) {
          const path = hooks.takePendingPath();
          if (path && event.docs.some(d=>d.path===path)) { openIndependentDocument(path); break; }
          independentDocView.notice = path ? '此文档已移动或不可访问。' : '';
          renderDocumentPane(); break;
        }
        independentDocView.notice = "";
        if (!independentDocView.currentPath) {
          const sortedDocs = sortProjectDocs(event.docs);
          const first = sortedDocs.find((doc) => !doc.is_standard) || sortedDocs[0];
          if (first) { openIndependentDocument(first.path); break; }
        }
        renderDocumentPane();
        break;
      }

      case "project.doc.view.read.done": {
        const request = independentDocView.requests.get(event.request_id);
        if (!request || request.operation !== "read" || request.path !== event.path
          || request.projectId !== event.project_id || event.request_id !== independentDocView.activeReadRequestId
          || independentDocView.projectId !== event.project_id || (event.view_id && independentDocView.viewId !== event.view_id)
          || independentDocView.currentPath !== event.path) break;
        independentDocView.requests.delete(event.request_id);
        if (independentDocView.dirty) break;
        hooks.getLibrary().read(event.project_id,event.path,event.content);
        independentDocView.currentContent = event.content;
        independentDocView.draft = event.content;
        independentDocView.mtime = typeof event.mtime === "number" ? event.mtime : 0;
        independentDocView.hash = typeof event.content_hash === "string" ? event.content_hash : "";
        independentDocView.notice = "";
        independentDocView.conflict = false;
        renderDocumentPane();
        break;
      }

      case "project.doc.view.write.done": {
        const request = independentDocView.requests.get(event.request_id);
        if (!request || request.operation !== "write" || request.projectId !== event.project_id || request.path !== event.path
          || independentDocView.projectId !== event.project_id || (event.view_id && independentDocView.viewId !== event.view_id)
          || independentDocView.currentPath !== event.path) break;
        independentDocView.requests.delete(event.request_id);
        independentDocView.saving = false;
        independentDocView.currentContent = request.content ?? independentDocView.draft;
        hooks.getLibrary().read(event.project_id,event.path,independentDocView.currentContent);
        independentDocView.mtime = typeof event.mtime === "number" ? event.mtime : independentDocView.mtime;
        independentDocView.hash = typeof event.content_hash === "string" ? event.content_hash : independentDocView.hash;
        independentDocView.dirty = independentDocView.draft !== independentDocView.currentContent;
        independentDocView.notice = independentDocView.dirty ? "保存完成；之后输入的修改仍未保存。" : "文档已保存。";
        if (!independentDocView.dirty && independentDocView.leaveNext) finishIndependentLeave(false);
        else renderDocumentPane();
        break;
      }

      case "project.doc.view.close.done": {
        const request = independentDocView.requests.get(event.request_id);
        if (request?.operation === "close" && request.projectId === event.project_id) independentDocView.requests.delete(event.request_id);
        break;
      }

      case "project.doc.view.error": {
        const request = independentDocView.requests.get(event.request_id);
        if (!request || request.projectId !== event.project_id || independentDocView.projectId !== event.project_id
          || (request.path && event.path && request.path !== event.path)) break;
        independentDocView.requests.delete(event.request_id);
        if (request.operation === "authorize") {
          independentDocView.authorization = "denied";
          independentDocView.viewId = "";
        } else if (request.operation === "write") {
          independentDocView.saving = false;
          if (/conflict|version|changed/i.test(event.code)) independentDocView.conflict = true;
        }
        independentDocView.notice = `${event.message}${event.code ? `（${event.code}）` : ""}`;
        renderDocumentPane();
        break;
      }

    }
  }
  return { independentDocView, independentRequest, closeIndependentView, authorizeIndependentProject,
    requestIndependentDocList, openIndependentDocument, saveIndependentDocument, finishIndependentLeave, receive };
}
