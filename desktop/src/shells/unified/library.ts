import type { ProjectDocItem } from '../../api/ws';

type Book = { project: string; path: string; read: number; pin: boolean; scroll: number; progress?: number; changed: number; source: string };
const key = 'star-library-v1';
const id = (project: string, path: string) => JSON.stringify([project, path]);
const labels = ['全部文档', '最近阅读', '我的收藏', '工作成果'];

// Metadata only: opening a saved reference always goes through the normal access flow.
export function createLibrary(escape: (value: string) => string) {
  const books = new Map<string, Book>();
  const versions = new Map<string, { current: string; previous?: string }>();
  let shelf = 0, query = '', projectQuery = '', showAllProjects = false;
  try {
    const rows = JSON.parse(localStorage.getItem(key) || '[]');
    for (const row of rows.slice(0, 1500)) {
      if (typeof row?.project === 'string' && typeof row.path === 'string' && typeof row.source === 'string'
          && [row.read,row.scroll,row.changed].every(Number.isFinite)) books.set(id(row.project,row.path),row);
    }
  } catch { /* blocked storage or malformed metadata */ }
  function persist() {
    try {
      const rows = [...books.values()].sort((a,b) => Number(b.pin)-Number(a.pin) || b.read-a.read || b.changed-a.changed);
      localStorage.setItem(key, JSON.stringify(rows.slice(0,1500)));
    } catch { /* session only */ }
  }
  function entry(project: string,path: string) {
    const k = id(project,path);
    if (!books.has(k)) books.set(k,{project,path,read:0,pin:false,scroll:0,changed:0,source:''});
    return books.get(k)!;
  }
  function catalog(project: string, docs: ProjectDocItem[]) {
    if (!project) return;
    const paths = new Set(docs.map(d => d.path));
    for (const [k,b] of books) if (b.project === project && !paths.has(b.path)) { books.delete(k); versions.delete(k); }
    for (const doc of docs) {
      const b = entry(project,doc.path);
      if (doc.recently_changed && !b.changed) b.changed = doc.mtime || 1;
    }
    persist();
  }
  function read(project:string,path:string,text:string) {
    if (!project || !path) return;
    entry(project,path).read = Date.now();
    const k = id(project,path), old = versions.get(k);
    if (text.length <= 200000 && old?.current !== text) {
      versions.set(k,{current:text,previous:old?.current});
      if (versions.size > 12) versions.delete(versions.keys().next().value!);
    } else if (text.length > 200000) versions.delete(k);
    persist();
  }
  function diff(project:string,path:string) {
    const pair = versions.get(id(project,path));
    if (pair?.previous === undefined) return '';
    const a=pair.previous.split('\n'), b=pair.current.split('\n');
    let start=0, end=0;
    while (start < Math.min(a.length,b.length) && a[start]===b[start]) start++;
    while (end < Math.min(a.length,b.length)-start && a[a.length-1-end]===b[b.length-1-end]) end++;
    return `<details class="library-diff"><summary>本次打开期间的变化 · 第 ${start+1} 行起</summary><pre>上次读取\n${escape(a.slice(start,a.length-end).join('\n'))}\n\n当前版本\n${escape(b.slice(start,b.length-end).join('\n'))}</pre></details>`;
  }
  function projectFilter(value:string){ projectQuery=value; showAllProjects=false; }
  function toggleProjects(){ showAllProjects=!showAllProjects; }
  function projectView(){ return {query:projectQuery,showAll:showAllProjects}; }
  function home(projects: string[], picker: string) {
    const allowed = new Set(projects);
    const results = [...books.values()].filter(b => allowed.has(b.project) && [true,b.read,b.pin,b.changed][shelf]
      && `${b.project} ${b.path}`.toLowerCase().includes(query.trim().toLowerCase()))
      .sort((a,b)=> (shelf===3 ? b.changed-a.changed : b.read-a.read) || a.path.localeCompare(b.path,'zh'));
    return `<section class="library-home">${picker}<div class="library-collection"><header class="library-heading"><h1>我的书架</h1><p>${allowed.size} 个工作区 · 打开文档时会重新确认访问权限</p></header>
      <label class="library-search"><input type="search" aria-label="搜索书阁" placeholder="搜索项目、文档名或路径" value="${escape(query)}"></label>
      <nav class="library-shelves">${labels.map((label,i)=>`<button type="button" data-shelf="${i}" aria-pressed="${shelf===i}">${label}</button>`).join('')}
      <button type="button" data-library="preview">本地预览</button><input hidden type="file" data-library-file></nav>
      <div class="library-grid">${results.map(b=>`<button type="button" class="library-book" data-library="open" data-project="${escape(b.project)}" data-path="${escape(b.path)}"><i aria-hidden="true">${b.pin?'★':'✧'}</i><strong>${escape(b.path.split('/').pop()!.replace(/\.md$/i,''))}</strong><small>${escape(b.project)}</small><span>${escape(b.path)}</span><em>${b.read ? '上次阅读 · ' + new Date(b.read).toLocaleDateString('zh-CN') : '尚未阅读'}</em>${Number.isFinite(b.progress) ? '<progress aria-label="阅读位置" value="' + Number(b.progress) + '" max="100"></progress>' : ''}</button>`).join('')}</div>
      ${results.length?'':`<p class="library-empty">${query?'没有匹配的文档': ['选择项目收录文档，或从本机打开文件。','读过的项目文档会出现在这里。','阅读时点亮星标，就能在这里找到它。','项目内已识别的文档写入会出现在这里。'][shelf]}</p>`}</div></section>`;
  }
  return {home,catalog,read,entry,persist,diff,projectFilter,toggleProjects,projectView,
    search(value:string){query=value;}, select(index:number){if(labels[index]) shelf=index;},
    changed(project:string,path:string,source:string){if(!project)return;Object.assign(entry(project,path),{changed:Date.now(),source});persist();},
  };
}
