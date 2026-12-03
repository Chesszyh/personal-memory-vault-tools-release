import {build} from 'esbuild';
import {readFile, writeFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const target = path.join(root, 'src/personal_vault/reader_static/vendor');
await build({stdin:{contents:'export {Doc, applyUpdate} from "yjs";', resolveDir:root},
  bundle:true, minify:true, format:'esm', platform:'browser', legalComments:'eof',
  outfile:path.join(target, 'page_yjs.js')});
const licenses = [];
for (const name of ['yjs', 'lib0', 'isomorphic.js']) {
  const license = await readFile(path.join(root, 'node_modules', name, 'LICENSE'), 'utf8');
  licenses.push(name + '\n\n' + license);
}
await writeFile(path.join(target, 'page-yjs-LICENSE'), licenses.join('\n\n'));
