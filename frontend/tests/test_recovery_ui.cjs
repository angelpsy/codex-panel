const assert = require('node:assert/strict');
const {createTestPanel} = require('./panel_fixture.cjs');
(async()=>{
 let response;
 const {panel:ctx,nodes} = await createTestPanel(async () => {
  if (response instanceof Error) throw response;
  return {...response, runs:[]};
 });
 response={apiVersion:3,dataReady:false,chats:[],readiness:{ready:false,message:'Waiting for Codex'}};
 await ctx.refresh();
 assert.equal(ctx.ui.online,false);
 assert.match(nodes.get('connection').textContent,/Waiting for Codex/);
 response={apiVersion:3,dataReady:true,chats:[],readiness:{ready:true,message:'Ready'}};
 await ctx.refresh();
 assert.equal(ctx.ui.online,true);assert.equal(nodes.get('error').textContent,'');
 response=new Error('Network unreachable');await ctx.refresh();
 assert.equal(ctx.ui.online,false);assert.match(nodes.get('connection').textContent,/Нет соединения с панелью/);
 response={apiVersion:3,dataReady:true,chats:[],readiness:{ready:true,message:'Ready'}};
 await ctx.refresh();
 assert.equal(ctx.ui.online,true);assert.equal(nodes.get('error').textContent,'');
 console.log('UI dependency wait and reconnection: passed');
})().catch(e=>{console.error(e);process.exitCode=1});
