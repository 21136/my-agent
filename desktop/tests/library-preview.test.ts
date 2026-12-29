import assert from 'node:assert/strict';
import { test } from 'node:test';
import { previewLocalFile } from '../src/shells/unified/library-preview.ts';
class El { children: El[]=[]; textContent=''; className=''; style:Record<string,string>={}; attrs:Record<string,string>={}; src=''; alt=''; title=''; tagName:string; ownerDocument:Doc; constructor(tagName:string,ownerDocument:Doc){this.tagName=tagName;this.ownerDocument=ownerDocument} append(...x:El[]){this.children.push(...x)} replaceChildren(...x:El[]){this.children=x} setAttribute(k:string,v:string){this.attrs[k]=v} }
class Doc {createElement(x:string){return new El(x,this)}}
const makeHost=()=>new El('host',new Doc()) as unknown as HTMLElement, first=(h:HTMLElement)=>(h as unknown as El).children[0];
function zip(entries:Record<string,string>){const locals:Buffer[]=[],centers:Buffer[]=[];let off=0;for(const [name,val] of Object.entries(entries)){const n=Buffer.from(name),d=Buffer.from(val),l=Buffer.alloc(30+n.length),c=Buffer.alloc(46+n.length);l.writeUInt32LE(0x04034b50);l.writeUInt16LE(20,4);l.writeUInt32LE(d.length,18);l.writeUInt32LE(d.length,22);l.writeUInt16LE(n.length,26);n.copy(l,30);c.writeUInt32LE(0x02014b50);c.writeUInt16LE(20,4);c.writeUInt16LE(20,6);c.writeUInt32LE(d.length,20);c.writeUInt32LE(d.length,24);c.writeUInt16LE(n.length,28);c.writeUInt32LE(off,42);n.copy(c,46);locals.push(l,d);centers.push(c);off+=l.length+d.length;}const cd=Buffer.concat(centers),e=Buffer.alloc(22);e.writeUInt32LE(0x06054b50);e.writeUInt16LE(Object.keys(entries).length,8);e.writeUInt16LE(Object.keys(entries).length,10);e.writeUInt32LE(cd.length,12);e.writeUInt32LE(off,16);return new Blob([...locals,cd,e]);}
test('safe text, unsupported type, and object URL cleanup',async()=>{const h=makeHost();await previewLocalFile(new File(['<script>no()</script>'],'a.ts'),h);assert.equal(first(h).children[2].textContent,'<script>no()</script>');await previewLocalFile(new File(['x'],'a.exe'),h);assert.match(first(h).textContent,/暂不支持/);const create=URL.createObjectURL,revoke=URL.revokeObjectURL;let n=0,r=0;URL.createObjectURL=(()=>`blob:${++n}`) as typeof URL.createObjectURL;URL.revokeObjectURL=(()=>{r++}) as typeof URL.revokeObjectURL;try{const clean=await previewLocalFile(new File(['x'],'a.png'),h);assert.equal(first(h).tagName,'img');clean();clean();assert.equal(r,1);}finally{URL.createObjectURL=create;URL.revokeObjectURL=revoke;}});
test('docx and xlsx are rendered as inert text',async()=>{const h=makeHost();await previewLocalFile(new File([zip({'word/document.xml':'<w:document><w:body><w:p><w:r><w:t>Hello &amp; world</w:t></w:r></w:p></w:body></w:document>'})],'a.docx'),h);assert.match(first(h).children[2].textContent,/Hello & world/);await previewLocalFile(new File([zip({'xl/sharedStrings.xml':'<sst><si><t>Alpha</t></si></sst>','xl/worksheets/sheet1.xml':'<worksheet><sheetData><row><c t="s"><v>0</v></c><c><v>42</v></c></row></sheetData></worksheet>'})],'a.xlsx'),h);assert.match(first(h).children[2].textContent,/Alpha\t42/);});


test('docx excludes wrapper text, xlsx output is capped, and PDF requires signature',async()=>{
  const h=makeHost();
  await previewLocalFile(new File([zip({'word/document.xml':'<w:document><w:outside>OUTSIDE</w:outside><w:body><w:p><w:r><w:t>INSIDE</w:t></w:r></w:p></w:body></w:document>'})],'a.docx'),h);
  assert.match(first(h).children[2].textContent,/INSIDE/); assert.doesNotMatch(first(h).children[2].textContent,/OUTSIDE/);
  const refs=Array.from({length:1200},()=>'<c t="s"><v>0</v></c>').join('');
  await previewLocalFile(new File([zip({'xl/sharedStrings.xml':'<sst><si><t>'+('A'.repeat(500))+'</t></si></sst>','xl/worksheets/sheet1.xml':'<worksheet><sheetData><row>'+refs+'</row></sheetData></worksheet>'})],'a.xlsx'),h);
  assert.ok(first(h).children[2].textContent.length < 201000);
  await previewLocalFile(new File(['not a pdf'],'bad.pdf',{type:'application/pdf'}),h); assert.match(first(h).textContent,/PDF 标识头/);
  await previewLocalFile(new File(['%PDF-1.7 content'],'ok.pdf',{type:'application/pdf'}),h); assert.match(first(h).textContent,/不嵌入显示/); assert.notEqual(first(h).tagName,'iframe');
});
