const assert = require('node:assert/strict');
const {createTestPanel} = require('./panel_fixture');
const action={id:'quality',label:'Ревью качества',model:'Luna',effort:'low'},chat={id:'chat'};
const run=(id,kind,time,status)=>({requestId:id,threadId:'chat',actionId:'quality',cancelKind:kind,createdAt:time,status});
(async()=>{
 const calls = [];
 const {panel:ctx} = await createTestPanel(async (path, body) => {
  if (path === '/api/state') return {apiVersion:3, chats:[], runs:[], readiness:{ready:true}};
  calls.push([path, body]);
 });
 let row=ctx.renderActionRow(action,chat,[]);
 assert.equal(row.tag,'div');assert.equal(row.children.length,2);
 assert.ok(row.children.every(n=>n.tag==='button'));assert.equal(row.children[1].disabled,true);
 await row.children[0].onclick();
 assert.equal(calls.at(-1)[0], '/api/run');
 assert.equal(calls.at(-1)[1].actionId, 'quality');
 row=ctx.renderActionRow(action,chat,[run('later','delete',3,'desktop_queued'),run('running','stop',1,'running'),run('next','delete',2,'desktop_queued')]);
 assert.equal(row.children[1].textContent,'■');
 await row.children[1].onclick();assert.equal(calls.at(-1)[1].requestId,'running');assert.equal(calls.at(-1)[0], '/api/cancel');
 await row.children[0].onclick();assert.equal(calls.at(-1)[0], '/api/run');
 row=ctx.renderActionRow(action,chat,[run('later','delete',3,'desktop_queued'),run('next','delete',2,'desktop_queued')]);
 assert.equal(row.children[1].textContent,'×');await row.children[1].onclick();assert.equal(calls.at(-1)[1].requestId,'next');
 const working=run('working',null,4,'running');working.cancelOperation={status:'working',kind:'stop'};
 row=ctx.renderActionRow(action,chat,[working]);assert.equal(row.children[1].disabled,true);assert.equal(row.children[0].disabled,false);
 ctx.ui.online=false;row=ctx.renderActionRow(action,chat,[run('next','delete',2,'desktop_queued')]);
 assert.equal(row.children[0].disabled,true);assert.equal(row.children[1].disabled,true);
 console.log('Grouped action row: launch, independent cancel, queue order and pending state passed');
})().catch(e=>{console.error(e);process.exitCode=1});
