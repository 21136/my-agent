import { existsSync, readFileSync } from 'node:fs';
import path from 'node:path';

// Serve only the runtime payload. No CDN, package installation or Python host bridge.
export function snippetAssets(root) {
  const files = new Set(['pyodide.js', 'pyodide.asm.js', 'pyodide.asm.wasm', 'python_stdlib.zip', 'pyodide-lock.json']);
  const read = file => readFileSync(path.join(root, 'node_modules/pyodide', file));
  const {packages} = JSON.parse(read('pyodide-lock.json'));
  function include(name) {
    const pkg = packages[name];
    if (files.has(pkg.file_name)) return;
    files.add(pkg.file_name);
    pkg.depends.forEach(include);
  }
  include('matplotlib');
  const installed = file => existsSync(path.join(root, 'node_modules/pyodide', file));
  return {
    name: 'local-snippet-assets',
    configureServer(server) {
      server.middlewares.use('/snippet-python', (req, res, next) => {
        const file = req.url.slice(1);
        if (!files.has(file) || !installed(file)) return next();
        res.setHeader('Content-Type', 'application/octet-stream');
        res.end(read(file));
      });
    },
    generateBundle() {
      for (const file of files) if (installed(file)) this.emitFile({type:'asset', fileName:`snippet-python/${file}`, source:read(file)});
    },
  };
}
