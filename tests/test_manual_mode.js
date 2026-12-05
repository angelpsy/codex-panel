const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync(__dirname+'/../src/web/index.html','utf8');
const block=html.slice(html.indexOf("    const modes=text("),html.indexOf('    for(const a of state.actions)'));
const text=()=>({children:[],append(x){this.children.push(x)},setAttribute(){}});
const ctx=vm.createContext({text,online:true,modeSwitch:false,c:{id:'busy-chat',status:'busy'},content:text(),
 state:{runs:[{threadId:'busy-chat',status:'running'}]}});
vm.runInContext('(function(){'+block+'})()',ctx);
assert.equal(ctx.content.children[0].children.length,3);
assert.ok(ctx.content.children[0].children.every(b=>!b.disabled));
ctx.modeSwitch=true;ctx.content=text();vm.runInContext('(function(){'+block+'})()',ctx);
assert.ok(ctx.content.children[0].children.every(b=>b.disabled));
ctx.modeSwitch=false;ctx.online=false;ctx.content=text();vm.runInContext('(function(){'+block+'})()',ctx);
assert.ok(ctx.content.children[0].children.every(b=>b.disabled));
console.log('Mode buttons: busy chat enabled, switching and offline disabled');
