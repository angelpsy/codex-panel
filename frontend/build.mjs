import {cp, mkdir, readdir} from 'node:fs/promises';
import {resolve} from 'node:path';
import {fileURLToPath} from 'node:url';

const source = fileURLToPath(new URL('./src/', import.meta.url));
const destination = process.argv[2] ? resolve(process.argv[2]) : fileURLToPath(new URL('./dist/', import.meta.url));
await mkdir(destination, {recursive: true});
for (const item of await readdir(source)) {
 if (item !== 'contracts') {
  await cp(resolve(source, item), resolve(destination, item), {recursive: true});
 }
}
