import hljs from 'highlight.js';
import { escapeHtml } from '../chat-state';
import { formatUserMessageHtml } from '../../user-message';
import { messageReadingLayout, prepareReadingBody } from './message-reading';

// RGI_Emoji matches whole sequences (flags, ZWJ families, skin tones, keycaps), not bare digits.
const onlyEmoji = new RegExp('^(?:\\p{RGI_Emoji}\\s*)+$', 'v');
export function isEmojiMessage(text: string): boolean {
  const value = text.trim();
  return value.length <= 256 && onlyEmoji.test(value);
}

function wrapCode(pre: HTMLElement): HTMLElement {
  const doc = pre.ownerDocument;
  const code = pre.querySelector(':scope > code');
  const language = [...(code?.classList ?? [])].find(c => c.startsWith('language-'))?.slice(9);
  const frame = doc.createElement('section');
  frame.className = 'msg-code';
  const bar = doc.createElement('div');
  bar.className = 'msg-code-head';
  bar.dataset.language = language || '代码';
  const button = doc.createElement('button');
  button.type = 'button';
  button.className = 'msg-code-copy';
  button.setAttribute('aria-label', '复制代码');
  button.setAttribute('aria-live', 'polite');
  const wrap = doc.createElement('button');
  wrap.type = 'button';
  wrap.className = 'msg-code-wrap';
  wrap.setAttribute('aria-label', '自动换行');
  wrap.setAttribute('aria-pressed', 'false');
  wrap.title = '自动换行';
  const normalized = ({ python: 'python', py: 'python', javascript: 'javascript', js: 'javascript', html: 'html', css: 'css' } as Record<string, string>)[(language ?? '').toLowerCase()];
  const kind = ({jsx:'jsx',tsx:'jsx',react:'jsx',vue:'vue'} as Record<string,string>)[language?.toLowerCase() ?? ''] ?? normalized;
  if (kind && kind !== 'python' && typeof kind === 'string') {
    const preview = doc.createElement('button');
    preview.type = 'button'; preview.className = 'snippet-action artifact-open';
    preview.dataset.snippetAction = 'artifact'; preview.dataset.snippetLanguage = kind;
    preview.textContent = '✦ 交互预览';
    bar.append(preview);
  }
  if (normalized) {
    const run = doc.createElement('button');
    run.type = 'button';
    run.className = 'snippet-action snippet-run';
    run.dataset.snippetAction = 'run';
    run.dataset.snippetLanguage = normalized;
    run.textContent = normalized === 'html' || normalized === 'css' ? '预览' : '运行';
    run.setAttribute('aria-label', `${run.textContent} ${normalized} 代码`);
    bar.append(wrap, run, button);
  } else bar.append(wrap, button);
  pre.tabIndex = 0;
  pre.setAttribute('role','region');
  pre.setAttribute('aria-label','代码，可横向滚动');
  pre.before(frame);
  frame.append(bar, pre);
  return frame;
}

export function bindMessageCopy(root: HTMLElement): void {
  root.addEventListener('click', async event => {
    if (!(event.target instanceof Element)) return;
    const wrap = event.target.closest<HTMLButtonElement>('.msg-code-head > button.msg-code-wrap');
    if (wrap) {
      const block = wrap.parentElement?.nextElementSibling;
      if (block?.tagName !== 'PRE') return;
      const enabled = block.classList.toggle('is-wrapped');
      wrap.setAttribute('aria-pressed', String(enabled));
      block.setAttribute('aria-label', enabled ? '代码，自动换行' : '代码，可横向滚动');
      return;
    }
    const button = event.target.closest<HTMLButtonElement>('.msg-code-head > button.msg-code-copy');
    const pre = button?.parentElement?.nextElementSibling;
    if (!button || pre?.tagName !== 'PRE' || button.disabled) return;
    button.disabled = true;
    try {
      await navigator.clipboard.writeText(pre.textContent ?? '');
      button.setAttribute('aria-label','已复制');
    } catch { button.setAttribute('aria-label','复制失败，请手动选择'); }
    window.setTimeout(() => { button.disabled = false; button.setAttribute('aria-label','复制代码'); }, 1600);
  });
}

function userText(text: string): string {
  if (!text.trim()) return escapeHtml(text);
  if (isEmojiMessage(text)) return `<div class="msg-emoji">${escapeHtml(text)}</div>`;
  const inline = escapeHtml(text).replace(/(?<!`)`([^`\r\n]+)`(?!`)/g, '<code>$1</code>');
  return `<div class="msg-text msg-${messageReadingLayout(text)}">${inline}</div>`;
}

// Never feed user prose, attachment names or raw HTML to the Markdown renderer.
export function userMessageParts(text: string): string {
  return formatUserMessageHtml(text, source => {
    const fence = /^ {0,3}(`{3,}|~{3,})[ \t]*([\w.+#-]*)[ \t]*\r?\n([\s\S]*?)^ {0,3}\1[ \t]*\r?$/gm;
    let start = 0;
    const parts: string[] = [];
    for (const match of source.matchAll(fence)) {
      parts.push(userText(source.slice(start,match.index)));
      const pre = document.createElement('pre');
      const code = document.createElement('code');
      const [, , language, body] = match;
      code.className = language ? `hljs language-${language}` : 'hljs';
      if (language && hljs.getLanguage(language)) code.innerHTML = hljs.highlight(body,{language,ignoreIllegals:true}).value;
      else code.textContent = body;
      pre.append(code);
      parts.push(wrapCode(pre).outerHTML);
      start = match.index! + match[0].length;
    }
    parts.push(userText(source.slice(start)));
    return parts.join('');
  });
}

function standaloneMedia(el: Element): boolean {
  return el.matches('img,video') || (el.matches('p,a') && !el.textContent?.trim() && !!el.querySelector('img,video')
    && [...el.children].every(child => child.matches('img,video,br,a:has(img)')));
}

/** Group adjacent prose, but keep code, tables, diagrams and media out of its surface. */
export function prepareMessageParts(body: HTMLElement): void {
  if (body.firstElementChild?.classList.contains('msg-parts')) return;
  const doc = body.ownerDocument;
  const parts = doc.createElement('div');
  parts.className = 'msg-parts';
  let prose: HTMLElement | null = null;
  const flush = () => {
    if (!prose) return;
    const reading = messageReadingLayout(prose.innerHTML) === 'reading' || !!prose.querySelector('h1,h2,h3,ul,ol,blockquote');
    prose.classList.add(reading ? 'msg-reading' : 'msg-bubble');
    if (reading) prepareReadingBody(prose);
    parts.append(prose);
    prose = null;
  };
  // Break only at authored boundaries. Move nodes rather than re-parsing rich text.
  let blockCount = 0;
  for (const node of [...body.childNodes]) {
    const el = node.nodeType === 1 ? node as HTMLElement : null;
    const emoji = el?.tagName === 'P' && !el.childElementCount && isEmojiMessage(el.textContent ?? '');
    const media = el && standaloneMedia(el);
    if (el?.tagName === 'HR') {
      flush();
      el.classList.add('msg-divider');
      parts.append(el);
      continue;
    }
    if (!prose) blockCount = 0;
    if (el && blockCount >= 2 && (el.matches('h1,h2,h3') ||
        (blockCount >= 4 && el.matches('p') && el.firstChild?.nodeName === 'STRONG'))) {
      flush();
      blockCount = 0;
    }
    if (el) blockCount++;
    if (el && (emoji || media || el.matches('pre,table,.mermaid-placeholder'))) {
      flush();
      const part = doc.createElement('div');
      if (el.tagName === 'PRE') { parts.append(wrapCode(el)); continue; }
      if (el.tagName === 'TABLE') {
        part.className = 'msg-table unified-reading-table';
        part.tabIndex = 0;
        part.setAttribute('role','region');
        part.setAttribute('aria-label','表格，可横向滚动');
      } else part.className = emoji ? 'msg-emoji' : media ? 'msg-media' : 'msg-diagram';
      part.append(el);
      parts.append(part);
    } else if (!prose && !el && !node.textContent?.trim()) parts.append(node);
    else {
      if (!prose) { prose = doc.createElement('div'); prose.className = 'msg-text'; }
      prose.append(node);
    }
  }
  flush();
  for (const pre of parts.querySelectorAll<HTMLElement>('.msg-text pre')) wrapCode(pre);
  body.replaceChildren(parts);
}

export function assistantMessageParts(html: string): string {
  const template = document.createElement('template');
  template.innerHTML = html;
  const body = template.content.ownerDocument.createElement('div');
  body.append(template.content);
  prepareMessageParts(body);
  return body.innerHTML;
}
