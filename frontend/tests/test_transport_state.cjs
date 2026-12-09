const assert = require('node:assert/strict');
(async () => {
 const {createTransport, createPanelGateway} = await import('../src/adapters/http.mjs');
 const {createCommands} = await import('../src/application/panel.mjs');
 let envelope;
 const request = createTransport({getToken:()=> 'test', fetch:async (path, options)=>{
  envelope = {path, ...options};
  return {ok:false,status:401,json:async()=>({error:'Pair again'})};
 }});
 await assert.rejects(request('/api/run', {threadId:'chat'}), error=>error.reason==='authentication_required');
 assert.equal(envelope.headers.Authorization, 'Bearer test');
 assert.equal(envelope.body, '{"threadId":"chat"}');
 let attempts=[], fail=true, ids=0;
 const commands=createCommands(createPanelGateway(async (path, body)=>{attempts.push(body);if(fail)throw Error('lost response')}),()=>String(++ids));
 await assert.rejects(commands.launch('review','chat'));
 fail=false;
 await commands.launch('review','chat');
 assert.equal(attempts[0].requestId,attempts[1].requestId);
 await commands.launch('review','chat');
 assert.notEqual(attempts[1].requestId,attempts[2].requestId);
 console.log('Transport and command identity tests passed');
})().catch(error=>{console.error(error);process.exitCode=1});
