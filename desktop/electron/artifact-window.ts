import { BrowserWindow, session } from 'electron';
import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

const libraries = {
  jsx: ['react/umd/react.production.min.js','react-dom/umd/react-dom.production.min.js','@babel/standalone/babel.min.js'],
  vue: ['vue/dist/vue.global.prod.js','@babel/standalone/babel.min.js'],
  html: [], css: [], javascript: [], png: [],
};
type Kind = keyof typeof libraries;
const quote = (s:string) => JSON.stringify(s).replaceAll('<','\\u003c');

// Only the unprivileged, sandboxed guest evaluates the supplied source or compilers.
async function guest(kind:Kind, source:string, modules:string) {
  const policy = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' blob:; img-src data: blob:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; connect-src 'none'">`;
  const report = `<script>const report=(...args)=>parent.postMessage(args.map(String).join(' ').slice(0,1500),'*');for(const method of ['log','warn','error','info'])console[method]=report;onerror=m=>report(m);onunhandledrejection=e=>report(e.reason);</script>`;
  const head = '<!doctype html>'+policy+'<meta charset="utf-8">'+report;
  if(kind==='html')return head+source;
  if(kind==='css')return head+`<style>${source}</style><main><h1>页面标题</h1><p>这是一段示例正文。</p><button>示例按钮</button></main>`;
  if(kind==='png')return head+`<style>body{margin:0;display:grid;place-items:center;min-height:100vh}img{max-width:100%}</style><img src="data:image/png;base64,${source}">`;
  const base=head+'<div id="root"></div>';
  if(kind==='javascript')return base+`<script>(async()=>{\n${source}\n})()</script>`;
  const libs=await Promise.all(libraries[kind].map(file=>readFile(path.join(modules,file),'utf8')));
  const compiler=kind==='vue'?await readFile(path.join(modules,'@vue/compiler-sfc/dist/compiler-sfc.esm-browser.js'),'utf8'):'';
  return base+libs.map(lib=>`<script>${lib.replace(/<\/script/gi,'<\\/script')}</script>`).join('')+`<script>
  (async()=>{
    let code=${quote(source)};
    const vue=${kind==='vue'};
    if(vue){
      const sfc=await import(URL.createObjectURL(new Blob([${quote(compiler)}],{type:'text/javascript'})));
      const {descriptor:d,errors}=sfc.parse(code);
      if(errors.length)throw errors[0];
      for(const style of d.styles){const el=document.createElement('style');el.textContent=style.content;document.head.append(el)}
      code=d.script||d.scriptSetup?sfc.compileScript(d,{id:'demo',inlineTemplate:true}).content:'export default {}';
      if(!d.scriptSetup && d.template)code+='\\nexport const __template='+JSON.stringify(d.template.content);
    }
    const compiled=Babel.transform(code,{filename:'demo.tsx',presets:['typescript','react'],plugins:['transform-modules-commonjs']}).code;
    const out={};
    const load=name=>{if(name==='vue'&&vue)return Vue;if(!vue&&name==='react')return React;if(!vue&&['react-dom','react-dom/client'].includes(name))return ReactDOM;throw Error('未内置依赖：'+name)};
    const app=Function('require','exports',compiled+'\\n;return exports.default || (typeof App!=="undefined"?App:null)')(load,out);
    if(vue){if(out.__template)app.template=out.__template;Vue.createApp(app).mount('#root')}
    else if(app && !document.getElementById('root').hasChildNodes())ReactDOM.createRoot(document.getElementById('root')).render(React.createElement(app));
  })().catch(e=>report(e.message));</script>`;
}

const shell=`<!doctype html><meta charset="utf-8"><title>成果预览 · 忆梦</title><style>
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at top left,#33437d,transparent 68%),#10172f;color:#f4f5ff;font:14px system-ui;display:flex;flex-direction:column;height:100vh}header{display:flex;align-items:center;gap:7px;padding:13px 18px}strong{margin-right:auto;letter-spacing:2px}button{background:#ffffff0d;color:inherit;border:1px solid #ffffff29;border-radius:16px;padding:6px 14px;cursor:pointer}button:hover,button[aria-pressed=true]{background:#c4d9ff;color:#132752}main{flex:1;min-height:0;margin:0 12px;overflow:auto}iframe{display:block;margin:auto;height:100%;border:none;border-radius:12px;background:white}details{padding:10px 20px;color:#c6d6ff}summary{cursor:pointer}pre{max-height:20vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;user-select:text}</style>
<header><strong>✦ 成果预览</strong><button data-size="100%" aria-pressed="true">自适应</button><button data-size="768px">平板</button><button data-size="390px">手机</button><button id="restart">重新运行</button></header><main></main><details><summary>控制台 · 离线隔离</summary><pre></pre></details>
<script>
const main=document.querySelector('main'),log=document.querySelector('pre'),details=document.querySelector('details');let frame,size='100%';
for(const b of document.querySelectorAll('[data-size]'))b.onclick=()=>{size=b.dataset.size;frame.style.width=size;for(const el of document.querySelectorAll('[data-size]'))el.setAttribute('aria-pressed',String(el===b))};
onmessage=e=>{if(e.source!==frame?.contentWindow||typeof e.data!=='string'||log.textContent.length>16000)return;log.textContent+=e.data.slice(0,1500)+'\\n';details.open=true};
window.start=html=>{const render=()=>{log.textContent='';details.open=false;frame=document.createElement('iframe');frame.sandbox='allow-scripts';frame.title='作品';frame.style.width=size;frame.srcdoc=html;main.replaceChildren(frame)};document.getElementById('restart').onclick=render;render()};</script>`;

let current:BrowserWindow|undefined;
export async function openArtifact(owner:BrowserWindow, kind:string, source:string, modules=path.join(__dirname,'../node_modules')) {
  if(typeof kind!=='string'||!Object.hasOwn(libraries,kind)||typeof source!=='string'||!source.trim()||source.length>(kind==='png'?3000000:65536)|| (kind==='png'&&!/^[A-Za-z0-9+/=]+$/.test(source)))throw Error('预览格式或大小不支持');
  const html=await guest(kind as Kind,source,modules);
  if(owner.isDestroyed())return;
  current?.destroy();
  const isolated=session.fromPartition('artifact-'+randomUUID(),{cache:false});
  isolated.setPermissionRequestHandler((_wc,_permission,answer)=>answer(false));
  isolated.setPermissionCheckHandler(()=>false);
  isolated.on('will-download',e=>e.preventDefault());
  isolated.webRequest.onBeforeRequest((request,done)=>done({cancel:! /^(data:|about:|blob:)/.test(request.url)}));
  const win=new BrowserWindow({parent:owner,show:false,width:1050,height:740,minWidth:520,minHeight:360,autoHideMenuBar:true,backgroundColor:'#10172f',webPreferences:{session:isolated,sandbox:true,contextIsolation:true,nodeIntegration:false,webviewTag:false,disableDialogs:true,devTools:false}});
  current=win;
  win.on('closed',()=>{if(current===win)current=undefined;isolated.webRequest.onBeforeRequest(null)});
  const wc=win.webContents;
  wc.setWindowOpenHandler(()=>({action:'deny'}));
  wc.on('will-navigate',e=>e.preventDefault());
  wc.on('will-frame-navigate',e=>{if(e.url!=='about:srcdoc')e.preventDefault()});
  wc.on('will-attach-webview',e=>e.preventDefault());
  try{
    await win.loadURL('data:text/html;charset=utf-8,'+encodeURIComponent(shell));
    await wc.executeJavaScript(`window.start(${quote(html)})`);
    win.show();
  }catch(error){if(!win.isDestroyed())win.destroy();throw error}
}
