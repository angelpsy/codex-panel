const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync(__dirname+'/../src/web/index.html','utf8');
const text=(tag,value='',cls='')=>({tag,textContent:value,children:[],attrs:{},append(...nodes){this.children.push(...nodes)},setAttribute(k,v){this.attrs[k]=v}});
let calls=[];
const ctx=vm.createContext({text,online:true,modeSwitch:false,
 api:async(...args)=>calls.push(args),refresh:async()=>{},$:()=>({}),manageQueue:()=>{},confirm:()=>false});
vm.runInContext(html.slice(html.indexOf('function renderChatControls('),html.indexOf('function detail()')),ctx);
(async()=>{
 const chat={id:'chat',status:'idle'};
 let parts=ctx.renderChatControls(chat,[]),buttons=parts[0].children;
 assert.equal(parts.length,2);assert.equal(buttons.length,4);
 assert.deepEqual(buttons.map(b=>b.disabled),[false,true,true,true]);
 parts=ctx.renderChatControls({...chat,queuePaused:true},[]);buttons=parts[0].children;
 assert.equal(parts.length,2);assert.equal(buttons.length,4);
 assert.deepEqual(buttons.map(b=>b.disabled),[false,false,true,true]);
 await buttons[1].onclick();assert.equal(calls[0][0],'/api/queue/unpause');
 buttons=ctx.renderChatControls({...chat,queuePaused:true,status:'busy'},[])[0].children;
 assert.equal(buttons[1].disabled,true);
 buttons=ctx.renderChatControls(chat,[{status:'waiting_for_chat'}])[0].children;
 assert.deepEqual(buttons.map(b=>b.disabled),[false,true,false,false]);
 ctx.online=false;buttons=ctx.renderChatControls({...chat,queuePaused:true},[])[0].children;
 assert.ok(buttons.every(b=>b.disabled));
 console.log('Permanent chat toolbar: stable controls and availability passed');
})().catch(e=>{console.error(e);process.exitCode=1});
