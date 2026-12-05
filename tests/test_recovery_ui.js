// Exercise reconnection state without opening Desktop or a browser.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync(__dirname+'/../src/web/index.html','utf8');
const refresh=html.slice(html.indexOf('async function refresh(){'),html.indexOf('\nasync function launch'));
const nodes=new Map();let response;
const ctx=vm.createContext({Date,Error,console,
 $:id=>{if(!nodes.has(id))nodes.set(id,{});return nodes.get(id)},
 api:async()=>{if(response instanceof Error)throw response;return response},render:()=>{},detail:()=>{}});
vm.runInContext('let loading=false,state=null,selected=null,online=false,dependencyNotice=false;'+refresh,ctx);
(async()=>{
 response={apiVersion:2,dataReady:false,chats:[],readiness:{ready:false,message:'Waiting for Codex'}};
 await vm.runInContext('refresh()',ctx);
 assert.equal(vm.runInContext('online',ctx),false);
 assert.match(nodes.get('connection').textContent,/Waiting for Codex/);
 response={apiVersion:2,dataReady:true,chats:[],readiness:{ready:true,message:'Ready'}};
 await vm.runInContext('refresh()',ctx);
 assert.equal(vm.runInContext('online',ctx),true);assert.equal(nodes.get('error').textContent,'');
 response=new Error('Network unreachable');await vm.runInContext('refresh()',ctx);
 assert.equal(vm.runInContext('online',ctx),false);assert.match(nodes.get('connection').textContent,/Нет соединения с панелью/);
 response={apiVersion:2,dataReady:true,chats:[],readiness:{ready:true,message:'Ready'}};
 await vm.runInContext('refresh()',ctx);
 assert.equal(vm.runInContext('online',ctx),true);assert.equal(nodes.get('error').textContent,'');
 console.log('UI dependency wait and reconnection: passed');
})().catch(e=>{console.error(e);process.exitCode=1});
