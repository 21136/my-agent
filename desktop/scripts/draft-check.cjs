const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const esbuild = require('esbuild');
const { chromium } = require('playwright');

const emit = (ok, summary) => console.log(JSON.stringify({ ok, summary }));
async function main() {
  const [, , draftArg, outputArg, filesArg] = process.argv;
  if (!draftArg || !outputArg || !filesArg || process.argv.length !== 5) throw new Error('用法: node desktop/scripts/draft-check.cjs <绝对draft目录> <绝对空输出目录> <JSON数组相对路径>');
  if (!path.isAbsolute(draftArg) || !path.isAbsolute(outputArg)) throw new Error('draft目录和输出目录必须是绝对路径');
  const draft = fs.realpathSync(draftArg), output = path.resolve(outputArg);
  const desktop = path.resolve(__dirname, '..'), srcRoot = path.join(desktop, 'src'), draftSrc = path.join(draft, 'desktop', 'src');
  if (!fs.statSync(draft).isDirectory() || !fs.statSync(draftSrc).isDirectory()) throw new Error('draft需包含 desktop/src');
  if (fs.existsSync(output)) { if (!fs.statSync(output).isDirectory() || fs.readdirSync(output).length) throw new Error('输出目录必须不存在或为空目录'); }
  else fs.mkdirSync(output, { recursive: true });
  const rawFiles = JSON.parse(filesArg);
  if (!Array.isArray(rawFiles) || rawFiles.some(x => typeof x !== 'string')) throw new Error('第三个参数必须是相对路径 JSON 数组');
  const overlays = new Map();
  for (const rel of rawFiles) {
    const normalized = rel.replaceAll('\\', '/').replace(/^desktop\/src\//, '');
    if (!/^desktop\/src\/.+\.(css|ts)$/.test(rel) || /[:\\]/.test(rel) || path.isAbsolute(rel) || normalized.split('/').some(p => p === '..' || p === '') || normalized.startsWith('/')) throw new Error(`不安全的相对路径: ${rel}`);
    const source = path.resolve(draftSrc, ...normalized.split('/'));
    if (!source.startsWith(draftSrc + path.sep) || fs.realpathSync(source) !== source || !fs.statSync(source).isFile()) throw new Error(`draft源文件不存在或越界: ${rel}`);
    const target = path.resolve(srcRoot, ...normalized.split('/'));
    if (!target.startsWith(srcRoot + path.sep)) throw new Error(`目标路径越界: ${rel}`);
    overlays.set(target, source);
  }
  const configPath = path.join(desktop, 'tsconfig.json'), config = ts.readConfigFile(configPath, ts.sys.readFile);
  if (config.error) throw new Error(ts.flattenDiagnosticMessageText(config.error.messageText, '\n'));
  const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, desktop, { noEmit: true }, configPath);
  const host = ts.createCompilerHost(parsed.options), originalRead = host.readFile.bind(host), originalExists = host.fileExists.bind(host);
  host.readFile = file => originalRead(overlays.get(path.resolve(file)) || file);
  host.fileExists = file => overlays.has(path.resolve(file)) || originalExists(file);
  const originalGetSourceFile = host.getSourceFile.bind(host);
  host.getSourceFile = (file, languageVersion, onError, shouldCreateNewSourceFile) => {
    const replacement = overlays.get(path.resolve(file));
    if (replacement) return ts.createSourceFile(file, fs.readFileSync(replacement, 'utf8'), languageVersion, true);
    return originalGetSourceFile(file, languageVersion, onError, shouldCreateNewSourceFile);
  };
  const program = ts.createProgram({ rootNames: [...new Set([...parsed.fileNames, ...[...overlays.keys()].filter(f => f.endsWith('.ts'))])], options: parsed.options, host });
  const diagnostics = ts.getPreEmitDiagnostics(program);
  if (diagnostics.length) throw new Error(`TypeScript检查失败 (${diagnostics.length}):\n` + diagnostics.slice(0, 30).map(d => `${d.file ? path.relative(desktop, d.file.fileName) : 'tsconfig'}${d.file && d.start != null ? ':' + (d.file.getLineAndCharacterOfPosition(d.start).line + 1) : ''}: ${ts.flattenDiagnosticMessageText(d.messageText, '\n')}`).join('\n'));
  const built = await esbuild.build({ absWorkingDir: desktop, entryPoints: [path.join(srcRoot, 'main.ts')], outfile: path.join(output, 'renderer.js'), bundle: true, write: false, platform: 'browser', format: 'iife', target: ['chrome120'], sourcemap: false, logLevel: 'silent', define: { 'import.meta.env.DEV': 'true', 'import.meta.env.VITE_MY_AGENT_BROWSER_WS_PORT': '8765' }, loader: { '.png': 'dataurl', '.jpg': 'dataurl', '.svg': 'dataurl', '.woff': 'dataurl', '.woff2': 'dataurl' }, plugins: [{ name: 'draft-overlay', setup(build) {
    build.onResolve({ filter: /.*/ }, args => {
      const base = path.resolve(args.resolveDir || path.dirname(args.importer || desktop), args.path);
      const candidates = [base, ...['.ts', '.tsx', '.js', '.jsx', '.css', '.json'].map(ext => base + ext), ...['.ts', '.tsx', '.js', '.jsx', '.css'].map(ext => path.join(base, 'index' + ext))];
      const match = candidates.find(candidate => overlays.has(candidate));
      return match ? { path: match } : undefined;
    });
    build.onLoad({ filter: /.*/ }, async args => {
      const absolute = path.resolve(args.path);
      const replacement = overlays.get(absolute);
      if (!replacement && absolute !== path.join(desktop, 'electron', 'evolution', 'conversation-id.ts') && ![srcRoot, path.join(desktop, 'node_modules'), path.join(desktop, 'public')].some(root =>
          absolute.startsWith(root + path.sep) && fs.realpathSync(absolute).startsWith(root + path.sep))) {
        throw new Error('渲染层依赖超出允许范围: ' + path.relative(desktop, absolute));
      }
      if (!replacement) return;
      const contents = await fs.promises.readFile(replacement);
      const ext = path.extname(args.path).toLowerCase();
      return { contents, loader: ext === '.css' ? 'css' : ext === '.json' ? 'json' : ext === '.svg' ? 'text' : 'default', resolveDir: path.dirname(args.path) };
    });
  } }] });
  const js = built.outputFiles.find(f => f.path.endsWith('.js'))?.text, css = built.outputFiles.filter(f => f.path.endsWith('.css')).map(f => f.text).join('\n');
  if (!js) throw new Error('esbuild未生成renderer脚本');
  const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'self' data: blob: 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'none'; object-src 'none'"><style>${css}</style></head><body><div id="app"></div><script>${js.replaceAll('</script', '<\\/script')}</script></body></html>`;
  const interactive = process.env.YM_LOCAL_DRAFT_PREVIEW === '1';
  const browser = await chromium.launch({ channel: 'chrome', headless: !interactive, chromiumSandbox: true }), errors = [];
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, reducedMotion: 'reduce', serviceWorkers: 'block', acceptDownloads: false });
    await context.setOffline(true);
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    page.on('filechooser', chooser => void chooser.setFiles([]));
    context.on('page', popup => { void popup.close(); errors.push('unexpected popup'); });
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => { if (new URL(r.url()).origin !== 'http://127.0.0.1' && !['data:', 'blob:', 'about:'].includes(new URL(r.url()).protocol)) errors.push(`unexpected request ${r.url()}`); });
    await context.route('**/*', async route => {
      const requestUrl = new URL(route.request().url());
      if (requestUrl.origin === 'http://127.0.0.1' && requestUrl.pathname === '/') return route.fulfill({ status: 200, contentType: 'text/html', body: html });
      const publicRoot = path.join(desktop, 'public');
      const assetPath = path.resolve(publicRoot, '.' + decodeURIComponent(requestUrl.pathname));
      if (requestUrl.origin === 'http://127.0.0.1' && assetPath.startsWith(publicRoot + path.sep) && fs.existsSync(assetPath) && fs.realpathSync(assetPath) === assetPath && fs.statSync(assetPath).isFile()) {
        const ext = path.extname(assetPath).toLowerCase(); const types = { '.webp':'image/webp','.png':'image/png','.jpg':'image/jpeg','.svg':'image/svg+xml','.woff2':'font/woff2' };
        if (!Object.hasOwn(types, ext)) return route.abort();
        return route.fulfill({ status: 200, contentType: types[ext], body: await fs.promises.readFile(assetPath) });
      }
      errors.push("blocked network request " + route.request().url()); return route.abort();
    });
    await page.addInitScript(() => {
      localStorage.setItem('theme', 'light'); localStorage.setItem('active_shell', 'unified');
      class MockSocket extends EventTarget { static CONNECTING=0; static OPEN=1; static CLOSING=2; static CLOSED=3; readyState=0; onopen=null; onmessage=null; onerror=null; onclose=null; constructor(){ super(); this.readyState=1; queueMicrotask(()=>{ const e=new Event('open'); this.dispatchEvent(e); this.onopen?.(e); }); } send(){} close(){this.readyState=3; const e=new Event('close');this.dispatchEvent(e);this.onclose?.(e);} }
      window.WebSocket = MockSocket;
      window.myAgentDesktop = { getSidecar: async () => ({ host: '127.0.0.1', port: 8765 }), getSessionLaneCapabilities: async () => ({ legacySessionLanes: false }), onSessionControl: () => () => {}, openExternal: async () => false, switchToCli: async () => {}, readConstellation: async () => ({ version: 1, stars: [], links: [] }), writeConstellation: async () => true, clearConstellation: async () => true };
    });
    await page.goto('http://127.0.0.1/?myAgentBrowserBridge=1', { waitUntil: 'domcontentloaded' }); await page.waitForTimeout(1200);
    if (!await page.locator('#app').evaluate(el => !!el.firstElementChild)) throw new Error('renderer未挂载应用根节点');
    const composer = page.locator('textarea:visible').first();
    if (await composer.count() !== 1) throw new Error('模拟聊天缺少可见输入框');
    await composer.click({ timeout: 3000 });
    await composer.fill('draft-check 模拟会话消息');
    if (await composer.inputValue() !== 'draft-check 模拟会话消息') throw new Error('聊天输入交互未改变受验状态');
    const backBottom = page.getByRole('button', { name: /回到底部|返回底部|到底部/ }).first();
    if (await backBottom.count()) { await backBottom.click({timeout:1500}); await page.waitForTimeout(100); }
    const broken = await page.evaluate(() => [...document.images].filter(i => i.offsetWidth && !i.naturalWidth).length);
    if (broken) throw new Error(`有 ${broken} 处可见图片未加载`);
    await page.screenshot({ path: path.join(output, 'day.png'), fullPage: true, animations: 'disabled' });
    const themeSwitch = page.locator('.chat-theme-switch');
    if (await themeSwitch.count() !== 1) throw new Error('缺少 .chat-theme-switch');
    const initialPressed = await themeSwitch.getAttribute('aria-pressed');
    await themeSwitch.click({ timeout: 3000 });
    await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
    const darkState = await page.evaluate(() => ({ pressed: document.querySelector('.chat-theme-switch')?.getAttribute('aria-pressed'), dark: document.documentElement.dataset.theme === 'dark' }));
    if ((initialPressed !== null && (initialPressed !== 'false' || darkState.pressed !== 'true')) || !darkState.dark) throw new Error(`夜间切换不一致: ${JSON.stringify(darkState)}`);
    await page.screenshot({ path: path.join(output, 'night.png'), fullPage: true, animations: 'disabled' });
    await themeSwitch.click();
    await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
    if (initialPressed !== await themeSwitch.getAttribute('aria-pressed')) throw new Error('日间按钮状态未恢复');
    const geometry = await page.evaluate(() => ({viewport:innerWidth,doc:document.documentElement.scrollWidth,app:document.querySelector('#app')?.getBoundingClientRect().width??0}));
    if (geometry.doc > geometry.viewport+2) throw new Error(`布局横向溢出: ${JSON.stringify(geometry)}`);
    if (errors.length) throw new Error(`浏览器运行错误/网络请求 (${errors.length}): ${errors.slice(0,8).join('; ')}`);
    if (interactive) {
      await composer.fill('');
      await page.evaluate(() => { document.title = '忆梦 · 离线副本预览（模拟数据，请勿输入隐私内容）'; });
      await new Promise(resolve => {
        const timer = setTimeout(resolve, 180000);
        page.once('close', () => { clearTimeout(timer); resolve(); });
      });
      if (errors.length) throw new Error(`试用期间遇到页面错误：${errors[0]}`);
    }
    emit(true, 'TypeScript全src通过；渲染层打包、模拟输入、日夜双向切换与横向布局检查通过。' +
      (initialPressed === null ? '' : '主题按钮 aria-pressed 状态同步。'));
  } finally { await browser.close(); }
}
main().catch(error => { emit(false,error?.message||String(error)); process.exitCode=1; });
