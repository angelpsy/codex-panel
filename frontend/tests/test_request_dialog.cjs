const assert = require('node:assert/strict');
const {createTestPanel} = require('./panel_fixture.cjs');

(async()=>{
 const calls=[];
 const action={id:'quality',label:'Ревью качества',model:'Luna',effort:'low'};
 const chat={id:'chat',title:'Тестовый чат',status:'idle'};
 const run=(id,createdAt,extra)=>({
  requestId:id,threadId:chat.id,actionId:action.id,chatTitle:chat.title,createdAt,...extra,
 });
 const missing=run('unknown',20,{status:'needs_attention',phase:'outcome_unknown'});
 const failing=run('cancellation',10,{
  status:'running',cancelKind:'stop',
  cancelOperation:{operationId:'operation',status:'failed',error:'Не удалось нажать Stop'},
 });
 const preSend=run('pre-send',5,{status:'needs_attention',error:'Desktop потерял фокус'});
 let runs=[missing,failing,preSend];
 const {panel,nodes}=await createTestPanel(async(path,body)=>{
  if(path==='/api/state')return {
   apiVersion:3,chats:[chat],runs,modes:[],actions:[action],
   lastUpdatedAt:40,readiness:{ready:true},
  };
  calls.push([path,body]);
  if(path==='/api/request/recheck'){
   runs=runs.map(r=>r.requestId==='unknown'?{...missing,status:'cancelled',phase:'cancelled',terminal:true}:r);
   return {outcome:'deleted'};
  }
  if(path==='/api/cancel'){
   runs=runs.map(r=>r.requestId==='cancellation'?{
    ...failing,status:'failed_group',terminal:true,turnStatus:'interrupted',
    cancelOperation:{...failing.cancelOperation,status:'stopped',error:null},
   }:r);
   return {};
  }
  return {};
 });
 const node=name=>nodes.get('request-dialog'+(name?'-'+name:''));
 const contents=element=>[element.textContent,...element.children.flatMap(contents)];
 await panel.refresh();
 nodes.get('chat-chat').onclick();
 const row=nodes.get('action-chat-quality-preset');
 row.onclick();
 row.onclick();
 assert.equal(node().open,true);
 assert.deepEqual(calls,[]);
 assert.equal(node('title').textContent,action.label);
 assert.equal(node('picker-label').hidden,false);
 assert.equal(node('picker').value,'unknown');
 assert.equal(node('cancel').hidden,true);
 assert.match(contents(node('details')).join(' '),/Desktop пока не подтвердил/);
 await node('recheck').onclick();
 assert.deepEqual(calls,[['/api/request/recheck',{requestId:'unknown',threadId:'chat'}]]);
 assert.equal(node('picker').value,'unknown','selection survives status updates');
 assert.equal(node('recheck').hidden,true);
 assert.match(contents(node('details')).join(' '),/Удалён из очереди/);

 node('picker').onchange({target:{value:'cancellation'}});
 assert.match(contents(node('details')).join(' '),/Не удалось нажать Stop/);
 assert.match(contents(node('details')).join(' '),/Выполняется/);
 assert.equal(node('cancel').hidden,false);
 runs=runs.map(r=>r.requestId==='cancellation'?{...failing,cancelKind:null,cancelUnavailable:'Запрос уже изменил состояние'}:r);
 await panel.refresh();
 assert.equal(node('cancel').hidden,true);
 await node('cancel').onclick();
 assert.equal(calls.length,1,'a stale cancellation is not dispatched');
 runs=runs.map(r=>r.requestId==='cancellation'?failing:r);
 await panel.refresh();
 await node('cancel').onclick();
 assert.deepEqual(calls.at(-1),['/api/cancel',{requestId:'cancellation',threadId:'chat',kind:'stop'}]);
 assert.match(contents(node('details')).join(' '),/Остановлен в Desktop/);

 node('picker').onchange({target:{value:'pre-send'}});
 assert.equal(node('recheck').hidden,true);
 await node('open').onclick();
 assert.deepEqual(calls.at(-1),['/api/open',{threadId:'chat'}]);
 assert.equal(node('review').hidden,false);
 node('review').onclick();
 assert.equal(node().open,false);
 assert.equal(calls.some(([path])=>path==='/api/run'),false);
 await nodes.get('action-chat-quality-preset').onclick();
 assert.equal(calls.at(-1)[0],'/api/run');

 const restore=run('restoration',50,{
  status:'completed_group',turnStatus:'completed',terminal:true,error:'Модель осталась прежней',
 });
 runs=[restore];
 await panel.refresh();
 nodes.get('action-chat-quality-preset').onclick();
 assert.match(contents(node('details')).join(' '),/Ответ получен/);
 assert.match(contents(node('details')).join(' '),/Модель осталась прежней/);
 node().oncancel({preventDefault(){}});
 assert.equal(node().open,false);
 assert.equal(calls.filter(([path])=>path==='/api/run').length,1);
 console.log('Request dialog: selection, reconciliation, stale cancellation and no resend passed');
})().catch(error=>{console.error(error);process.exitCode=1});
