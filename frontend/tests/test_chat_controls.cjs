const assert = require('node:assert/strict');
const {createTestPanel} = require('./panel_fixture.cjs');
(async()=>{
 const calls = [];
 const {panel:ctx} = await createTestPanel(async (...args) => {
  if (args[0] === '/api/state') return {apiVersion:3, chats:[], runs:[], readiness:{ready:true}};
  calls.push(args);
 });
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
 ctx.ui.online=false;buttons=ctx.renderChatControls({...chat,queuePaused:true},[])[0].children;
 assert.ok(buttons.every(b=>b.disabled));
 console.log('Permanent chat toolbar: stable controls and availability passed');
})().catch(e=>{console.error(e);process.exitCode=1});
