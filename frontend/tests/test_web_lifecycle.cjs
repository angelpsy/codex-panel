const assert = require('node:assert/strict');
(async()=>{
 const {createPanelView} = await import('../src/view/panel.mjs');
 const {createPanelApplication} = await import('../src/application/panel.mjs');
 function target(extra={}) {
  const events=new Map();
  return {events, ...extra,
   addEventListener(type, callback){if(!events.has(type))events.set(type,new Set());events.get(type).add(callback)},
   removeEventListener(type, callback){events.get(type)?.delete(callback)},
  };
 }
 const nodes=new Map();
 const document=target({getElementById(id){
  if(!nodes.has(id))nodes.set(id,{setAttribute(){},replaceChildren(){}});
  return nodes.get(id);
 }});
 const window=target();
 const timers=new Set();
 const replies=[];
 const app=createPanelApplication({
  gateway:{snapshot:()=>new Promise(resolve=>replies.push(resolve))},
  timers:{
   setTimer(callback){timers.add(callback);return callback},
   clearTimer(callback){timers.delete(callback)},
  },
 });
 const view=createPanelView({document,window,store:app.store,commands:app.commands});
 const subscribe=refresh=>{
  document.addEventListener('visibilitychange',refresh);
  window.addEventListener('online',refresh);
  return ()=>{
   document.removeEventListener('visibilitychange',refresh);
   window.removeEventListener('online',refresh);
  };
 };
 function snapshot(message){return {apiVersion:3,chats:[],runs:[],readiness:{ready:true,message}}}
 view.mount();
 const old=app.start(subscribe);
 await Promise.resolve();
 assert.equal(replies.length,1);
 assert.equal(app.refresh(),old,'one request per poll generation');
 view.mount();
 const fresh=app.start(subscribe);
 await Promise.resolve();
 assert.equal(replies.length,2,'a hung old request does not block remount');
 assert.equal(timers.size,1);
 assert.equal(document.events.get('fullscreenchange').size,1);
 assert.equal(window.events.get('online').size,1);
 replies[1](snapshot('Fresh'));await fresh;
 replies[0](snapshot('Old'));await old;
 assert.equal(nodes.get('connection').textContent,'● Fresh');
 const pending=app.refresh();
 await Promise.resolve();
 view.unmount();app.stop();
 view.unmount();app.stop();
 replies[2](snapshot('Late'));await pending;
 assert.equal(nodes.get('connection').textContent,'● Fresh');
 assert.equal(app.store.state.snapshot.readiness.message,'Fresh');
 assert.equal(timers.size,0);
 for(const surface of [document,window])for(const handlers of surface.events.values())assert.equal(handlers.size,0);
 assert.equal(nodes.get('connect').onclick,null);
 console.log('Web lifecycle tests passed');
})().catch(error=>{console.error(error);process.exitCode=1});
