import {createHash} from 'node:crypto';
import {readFile,writeFile} from 'node:fs/promises';
import {execFileSync} from 'node:child_process';
const root=new URL('../node_modules/pyodide/',import.meta.url);
const {packages,info}=JSON.parse(await readFile(new URL('pyodide-lock.json',root),'utf8'));
const seen=new Set();
function collect(name){
  if(seen.has(name))return;
  seen.add(name);
  packages[name].depends.forEach(collect);
}
collect('matplotlib');
for(const name of seen){
  const {file_name,sha256}=packages[name];
  const dest=new URL(file_name,root);
  const valid=data=>createHash('sha256').update(data).digest('hex')===sha256;
  if(valid(await readFile(dest).catch(()=>Buffer.alloc(0))))continue;
  const data=execFileSync('curl',['-fsSL','--max-time','60','--retry','1',`https://cdn.jsdelivr.net/pyodide/v${info.version}/full/${file_name}`],{maxBuffer:40000000});
  if(!valid(data))throw Error(`Invalid checksum: ${name}`);
  await writeFile(dest,data);console.log(name,data.length);
}
