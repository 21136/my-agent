import DOMPurify from 'dompurify';

type Language = 'javascript' | 'python' | 'html' | 'css';
type Notify = (state: 'running' | 'ok' | 'error', text: string) => void;
const pythonFiles = ['pyodide.js', 'pyodide.asm.js', 'pyodide.asm.wasm', 'python_stdlib.zip', 'pyodide-lock.json'];

// This program runs solely in a disposable worker under an opaque-origin iframe.
// Neither the frame document nor the worker bootstrap interpolates user text.
const workerSource = String.raw`
self.onmessage = async ({data:{source, files, plots}}) => {
  const send = self.postMessage.bind(self);
  let output = '', last = 0;
  const log = (...args) => {
    if (output.length >= 16384) return;
    output += args.map(x => { try { return typeof x === 'string' ? x : JSON.stringify(x) ?? String(x); } catch { return String(x); } }).join(' ').slice(0,16384-output.length) + '\n';
    if (output.length >= 16384) output += '… 输出已截断';
    if (performance.now()-last>100) { send(['running',output]); last=performance.now(); }
  };
  try {
    if (files) {
      const runtime = name => URL.createObjectURL(new Blob([files[name]],{type:'text/javascript'}));
      importScripts(runtime('pyodide.js'),runtime('pyodide.asm.js'));
      self.fetch = async url => {
        const name = String(url).split('/').pop();
        if (!Object.hasOwn(files,name)) throw Error('离线环境不支持联网');
        return new Response(files[name],{headers:{'Content-Type':name.endsWith('.wasm')?'application/wasm':'application/octet-stream'}});
      };
      const py = await loadPyodide({indexURL:'https://local.invalid/', stdout:log, stderr:log, stdin:()=>null});
      if (plots) {
        await py.loadPackage('matplotlib');
        py.runPython("import matplotlib; matplotlib.use('Agg')");
      }
      send(['ready']);
      const value = await py.runPythonAsync(source);
      if (value !== undefined) log(String(value));
      if (plots) {
        const png=py.runPython("import matplotlib.pyplot as plt, io, base64\n_buf=io.BytesIO()\nif plt.get_fignums(): plt.gcf().savefig(_buf,format='png',dpi=120)\nbase64.b64encode(_buf.getvalue()).decode() ");
        if (png.length>3000000) throw Error('图表过大，请缩小画布');
        if (png) send(['plot',png]);
      }
    } else {
      for(const method of ['log','info','warn','error','debug','dir']) console[method]=log;
      send(['ready']);
      const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
      const value = await new AsyncFunction(source)();
      if(value !== undefined) log(value);
    }
    send(['ok',output || '执行结束，没有输出。']);
  } catch(e) { send(['error',output+String(e).slice(-4096)]); }
};`;

const runner = `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' blob:; worker-src blob:; connect-src 'none'; base-uri 'none'">
<script>
window.onmessage = e => {
  if(e.source!==parent || !e.ports[0]) return;
  window.onmessage=null;
  const port=e.ports[0];
  const worker=new Worker(URL.createObjectURL(new Blob([e.data.program],{type:'text/javascript'})));
  worker.onmessage=({data})=>{if(Array.isArray(data) && typeof data[0]==='string' && (data[1]===undefined || typeof data[1]==='string')) port.postMessage([data[0],data[1]?.slice(0,data[0]==='plot'?3000000:21000)])};
  worker.onerror=e=>port.postMessage(['error',e.message || '执行器启动失败']);
  worker.postMessage(e.data.payload);
};
</script>`;

function preview(language: 'html'|'css', source: string) {
  const sample = '<main><h1>页面标题</h1><p>这是一段示例正文。</p><button>示例按钮</button></main>';
  const html = language === 'css' ? `<style>${source}</style>${sample}` : source;
  const clean = DOMPurify.sanitize('<div></div>'+html, {
    USE_PROFILES: {html:true}, FORBID_TAGS:['base','link','meta','form','iframe','object','embed','script','audio','video','source','track'],
    FORBID_ATTR:['href','srcset','action','formaction','ping','target','download','autofocus','is'],
  });
  return `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><style>body{background:white;color:#202944;font:16px system-ui;padding:12px;overflow-wrap:anywhere}img{max-width:100%}</style>${clean}`;
}

export function runSnippet(language: Language, source: string, host: HTMLElement, notify: Notify): () => void {
  if (!source.trim() || source.length>65536) throw Error('请运行非空且不超过 64K 字符的代码片段。');
  const frame = document.createElement('iframe');
  frame.referrerPolicy = 'no-referrer';
  if (language==='html' || language==='css') {
    frame.title = '离线静态预览';
    frame.setAttribute('sandbox','');
    frame.srcdoc = preview(language,source);
    host.replaceChildren(frame);
    notify('ok',language==='css'?'已将样式应用到示例页面。':'静态预览 · 不执行脚本或加载外部资源');
    return () => {};
  }
  frame.setAttribute('sandbox','allow-scripts');
  frame.hidden=true;
  frame.style.display='none';
  const channel = new MessageChannel();
  const controller = new AbortController();
  let closed=false;
  let started=false;
  const stop=()=>{
    closed=true;
    clearTimeout(timer);
    controller.abort();
    channel.port1.close();
    frame.remove();
  };
  const fail=(message:string)=>{ if(!closed){stop();notify('error',message);} };
  let timer=window.setTimeout(()=>fail('离线运行环境加载超时。'),30000);
  channel.port1.onmessage=({data:[status,text]})=>{
    if(closed)return;
    if(status==='plot' && typeof text==='string' && /^iVBOR[A-Za-z0-9+/=]+$/.test(text)) {
      const image=document.createElement('img'); image.alt='Python 图表'; image.src='data:image/png;base64,'+text;
      host.append(image); host.dispatchEvent(new Event('plot-ready'));
    } else if(status==='ready' && !started) {
      started=true;
      clearTimeout(timer);
      timer=window.setTimeout(()=>fail('已停止：运行超过 10 秒。'),10000);
      notify('running','正在运行…');
    } else if (status==='running' || status==='ok' || status==='error') {
      if(status!=='running') stop();
      notify(status,text ?? '');
    }
  };
  notify('running',language==='python'?'正在加载本地 Python…':'正在启动…');
  frame.addEventListener('load',async()=>{
    try {
      const files: Record<string,ArrayBuffer> = {};
      const plots=language==='python' && /\b(matplotlib|pylab|numpy)\b/.test(source);
      const load=async (name:string)=>{
        const response=await fetch(new URL(`./snippet-python/${name}`,document.baseURI),{signal:controller.signal,credentials:'omit',redirect:'error'});
        if(!response.ok) throw Error(name.endsWith('.whl')?'请在 desktop 运行 npm run setup:plots 并重启桌面端':'无法加载本地 Python 运行环境');
        files[name]=await response.arrayBuffer();
      };
      if(language==='python') await Promise.all(pythonFiles.map(load));
      if(plots){
        const {packages}=JSON.parse(new TextDecoder().decode(files['pyodide-lock.json']));
        const wheels=new Set<string>();
        function collect(name:string){
          const pkg=packages[name];
          if(wheels.has(pkg.file_name))return;
          wheels.add(pkg.file_name);pkg.depends.forEach(collect);
        }
        collect('matplotlib');await Promise.all([...wheels].map(load));
      }
      if(!closed) frame.contentWindow?.postMessage({program:workerSource,payload:{source,plots,files:language==='python'?files:null}},'*',[channel.port2,...Object.values(files)]);
    } catch(error) {fail(String(error));}
  },{once:true});
  frame.srcdoc=runner;
  host.replaceChildren(frame);
  return stop;
}
