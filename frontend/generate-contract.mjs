import {readFileSync, writeFileSync} from 'node:fs';

const schema = JSON.parse(readFileSync(new URL('../contracts/http/v3.schema.json', import.meta.url)));
const output = new URL('./src/contracts/v3.d.ts', import.meta.url);

function typeOf(rule) {
 if (rule.$ref) return rule.$ref.split('/').at(-1);
 if (rule.anyOf) return rule.anyOf.map(typeOf).join(' | ');
 if ('const' in rule) return JSON.stringify(rule.const);
 if (rule.enum) return rule.enum.map(JSON.stringify).join(' | ');
 if (Array.isArray(rule.type)) return rule.type.map(type => typeOf({...rule, type})).join(' | ');
 switch (rule.type) {
  case 'object': {
   const required = new Set(rule.required);
   const fields = Object.entries(rule.properties ?? {}).map(([key, value]) =>
    `${JSON.stringify(key)}${required.has(key) ? '' : '?'}: ${typeOf(value)};`);
   if (!fields.length) return 'Record<string, unknown>';
   return '{ ' + fields.join(' ') + ' }';
  }
  case 'array': return `Array<${typeOf(rule.items)}>`;
  case 'integer':
  case 'number': return 'number';
  case 'string':
  case 'null':
  case 'boolean': return rule.type;
  default: throw new Error(`Unsupported contract definition: ${JSON.stringify(rule)}`);
 }
}

const types = '// Generated from contracts/http/v3.schema.json.\n' +
 Object.entries(schema.$defs).map(([name, value]) => `export type ${name} = ${typeOf(value)};\n`).join('');
if (process.argv.includes('--check')) {
 if (readFileSync(output, 'utf8') !== types) throw new Error('Run npm run generate-contract in frontend');
} else {
 writeFileSync(output, types);
}
