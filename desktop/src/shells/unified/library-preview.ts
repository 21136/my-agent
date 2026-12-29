const MAX_FILE = 32 * 1024 * 1024, MAX_ENTRY = 4 * 1024 * 1024, MAX_TOTAL = 16 * 1024 * 1024, MAX_ENTRIES = 256, MAX_RATIO = 100, MAX_OUTPUT_CHARS = 200_000;
const decoder = new TextDecoder();
function note(host: HTMLElement, text: string) { const p = host.ownerDocument.createElement('p'); p.className = 'library-preview-message'; p.textContent = text; host.replaceChildren(p); }
function renderText(host: HTMLElement, name: string, text: string, kind: string) { const box = host.ownerDocument.createElement('section'); const title = host.ownerDocument.createElement('h3'); title.textContent = name; const badge = host.ownerDocument.createElement('small'); badge.textContent = kind; const pre = host.ownerDocument.createElement('pre'); pre.textContent = text; box.append(title, badge, pre); host.replaceChildren(box); }
function findEnd(b: Uint8Array) { const v = new DataView(b.buffer, b.byteOffset, b.byteLength); for (let i = b.length - 22; i >= Math.max(0, b.length - 65557); i--) if (v.getUint32(i, true) === 0x06054b50) return i; throw Error('ZIP 目录损坏或不受支持。'); }
async function unzip(file: File) {
  if (file.size > MAX_FILE) throw Error('文件过大，已停止解压预览。');
  const b = new Uint8Array(await file.arrayBuffer()), v = new DataView(b.buffer, b.byteOffset, b.byteLength), e = findEnd(b);
  const count = v.getUint16(e + 10, true), size = v.getUint32(e + 12, true); let at = v.getUint32(e + 16, true), total = 0;
  if (count > MAX_ENTRIES || at + size > e) throw Error('ZIP 内容超过安全预览限制。');
  const out = new Map<string, Uint8Array>();
  for (let i = 0; i < count; i++) {
    if (at + 46 > b.length || v.getUint32(at, true) !== 0x02014b50) throw Error('ZIP 目录项无效。');
    const flags = v.getUint16(at + 8, true), method = v.getUint16(at + 10, true), packedSize = v.getUint32(at + 20, true), unpackedSize = v.getUint32(at + 24, true), nl = v.getUint16(at + 28, true), xl = v.getUint16(at + 30, true), cl = v.getUint16(at + 32, true), local = v.getUint32(at + 42, true), next = at + 46 + nl + xl + cl;
    if (next > b.length || flags & 1) throw Error('加密或损坏的 ZIP 不支持预览。');
    const name = decoder.decode(b.subarray(at + 46, at + 46 + nl));
    if (name.startsWith('/') || name.split(/[\\/]/).includes('..')) throw Error('ZIP 路径无效。');
    if (!name.endsWith('/')) {
      if (unpackedSize > MAX_ENTRY || total + unpackedSize > MAX_TOTAL || (packedSize ? unpackedSize / packedSize > MAX_RATIO : unpackedSize > 0)) throw Error('解压内容超过安全预览限制。');
      if (local + 30 > b.length || v.getUint32(local, true) !== 0x04034b50) throw Error('ZIP 数据无效。');
      const start = local + 30 + v.getUint16(local + 26, true) + v.getUint16(local + 28, true);
      if (start + packedSize > b.length) throw Error('ZIP 数据被截断。');
      const data = method === 0 ? b.slice(start, start + packedSize) : await inflate(b.subarray(start, start + packedSize), method, unpackedSize);
      if (data.length !== unpackedSize) throw Error('ZIP 解压长度校验失败。'); total += data.length; out.set(name, data);
    }
    at = next;
  }
  return out;
}
async function inflate(data: Uint8Array, method: number, expected: number) {
  if (method !== 8 || typeof DecompressionStream === 'undefined') throw Error('此 ZIP 压缩方式不支持预览。');
  try {
    const reader = new Blob([new Uint8Array(data).buffer as ArrayBuffer]).stream().pipeThrough(new DecompressionStream('deflate-raw')).getReader();
    const chunks: Uint8Array[] = []; let length = 0;
    while (true) {
      const { value, done } = await reader.read(); if (done) break; length += value.byteLength;
      if (length > expected || length > MAX_ENTRY) { await reader.cancel(); throw Error('解压内容超过安全预览限制。'); }
      chunks.push(value);
    }
    const result = new Uint8Array(length); let offset = 0;
    for (const chunk of chunks) { result.set(chunk, offset); offset += chunk.byteLength; }
    return result;
  } catch (error) {
    if (error instanceof Error && error.message.includes('安全预览')) throw error;
    throw Error('当前环境无法安全解压此 Office 文件。');
  }
}
function xmlText(s: string) { return s.replace(/<!--[\s\S]*?-->/g, '').replace(/<[^>]*>/g, ' ').replace(/&(#x[\da-f]+|#\d+|amp|lt|gt|quot|apos);/gi, (_m, x: string) => { const named: Record<string,string> = {amp:'&',lt:'<',gt:'>',quot:'"',apos:"'"}; if (x[0] !== '#') return named[x.toLowerCase()] ?? ''; const n = x[1].toLowerCase() === 'x' ? parseInt(x.slice(2),16) : parseInt(x.slice(1),10); return Number.isFinite(n) && n >= 0 && n <= 0x10ffff ? String.fromCodePoint(n) : ''; }).replace(/[ \t\f\v]+/g,' ').trim(); }
async function office(file: File, host: HTMLElement, kind: 'docx'|'xlsx') {
  const files = await unzip(file);
  if (kind === 'docx') {
    const raw = files.get('word/document.xml'); if (!raw) throw Error('未找到 Word 正文。');
    const xml = decoder.decode(raw), body = /<w:body(?:\s[^>]*)?>([\s\S]*?)<\/w:body>/.exec(xml)?.[1];
    if (body === undefined) throw Error('Word 正文 XML 结构无效，已拒绝预览。');
    const paragraphs = [...body.matchAll(/<w:p(?:\s[^>]*)?>([\s\S]*?)<\/w:p>/g)].map(m => xmlText(m[1])).filter(Boolean);
    renderText(host,file.name,paragraphs.join('\n') || '文档没有可显示的文字。','Word 文本预览'); return;
  }
  const ss = files.get('xl/sharedStrings.xml'), strings = ss ? [...decoder.decode(ss).matchAll(/<si(?:\s|>)[\s\S]*?<\/si>/g)].map(x=>xmlText(x[0])) : [];
  const sheets = [...files.keys()].filter(x=>/^xl\/worksheets\/sheet\d+\.xml$/i.test(x)).sort(); if (!sheets.length) throw Error('未找到 Excel 工作表。');
  let remaining = MAX_OUTPUT_CHARS; const output: string[] = [];
  for (const x of sheets) {
    const xml=decoder.decode(files.get(x)!); const rows: string[]=[];
    for (const row of xml.matchAll(/<row(?:\s|>)[\s\S]*?<\/row>/g)) {
      const cells: string[]=[];
      for (const c of row[0].matchAll(/<c\b([^>]*)>([\s\S]*?)<\/c>/g)) {
        const type=/\bt="([^"]+)"/.exec(c[1])?.[1], val=/<v(?:\s|>)\s*([^<]*)<\/v>/.exec(c[2])?.[1]??'';
        const value = type==='s' ? strings[Number(val)]??'' : type==='inlineStr' ? xmlText(c[2]) : val;
        const room = Math.max(0, remaining); const bounded = value.slice(0, room); remaining -= bounded.length; cells.push(bounded);
        if (remaining === 0 && value.length > bounded.length) break;
      }
      rows.push(cells.join('\t')); if (remaining === 0) break;
    }
    output.push(x.split('/').pop()+'\n'+rows.join('\n')); if (remaining === 0) break;
  }
  renderText(host,file.name,output.join('\n\n'),'Excel 工作表文本预览（最多 200,000 字符）');
}

export async function previewLocalFile(file: File, host: HTMLElement): Promise<() => void> {
  let url: string|undefined, done=false; const cleanup=()=>{if(done)return;done=true;if(url)URL.revokeObjectURL(url);url=undefined;};
  try {
    host.replaceChildren(); if(file.size>MAX_FILE) throw Error('文件超过 32 MB，无法预览。'); const name=file.name.toLowerCase();
    if (/\.(png|jpe?g|gif|webp|bmp|avif)$/.test(name) || (/^image\/(png|jpeg|gif|webp|bmp|avif)$/.test(file.type))) { url=URL.createObjectURL(file); const img=host.ownerDocument.createElement('img'); img.alt=file.name; img.src=url; img.style.maxWidth='100%'; img.style.maxHeight='75vh'; host.replaceChildren(img); return cleanup; }
    if (/\.pdf$/.test(name) || file.type==='application/pdf') {
      if (file.type && file.type.toLowerCase() !== 'application/pdf') throw Error('文件 MIME 类型与 PDF 不符，已拒绝预览。');
      const signature = new Uint8Array(await file.slice(0, 5).arrayBuffer());
      if (signature.length !== 5 || decoder.decode(signature) !== '%PDF-') throw Error('文件缺少 PDF 标识头，已拒绝预览。');
      note(host,'已确认这是 PDF 文件；当前桌面 CSP 与沙箱 iframe 不保证浏览器 PDF 插件可用，因此不嵌入显示。请使用书阁的打开/下载操作或系统 PDF 阅读器。'); return cleanup;
    }
    if (/\.docx$/.test(name)) await office(file,host,'docx'); else if (/\.xlsx$/.test(name)) await office(file,host,'xlsx'); else {
      const ext=name.split('.').pop()??'', langs:Record<string,string>={ts:'TypeScript',tsx:'TSX',js:'JavaScript',jsx:'JSX',py:'Python',json:'JSON',html:'HTML',css:'CSS',md:'Markdown',sh:'Shell',ps1:'PowerShell',yml:'YAML',yaml:'YAML',xml:'XML',sql:'SQL',rs:'Rust',go:'Go',java:'Java',c:'C',cpp:'C++',cs:'C#',toml:'TOML'};
      if (!langs[ext] && !/\.(txt|log|csv|tsv|ini|cfg|conf|env|bat|diff|patch|rst)$/.test(name) && !file.type.startsWith('text/')) note(host,'该文件类型暂不支持预览，请使用下载或其他本地应用打开。');
      else renderText(host,file.name,await file.text(),langs[ext]??'文本');
    }
    return cleanup;
  } catch(err) { cleanup(); note(host,err instanceof Error?err.message:'文件无法预览。'); return cleanup; }
}
