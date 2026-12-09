const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createTestPanel} = require('./panel_fixture.cjs');

test('same view and commands work with HTTP and an in-memory gateway', async () => {
 if (!globalThis.crypto) globalThis.crypto = require('node:crypto').webcrypto;

 async function run(useMock) {
  const chats = [{id:'chat', title:'Fixture', status:'idle'}];
  const sent = [];
  const snapshot = () => ({apiVersion:3, chats, modes:[], runs:[], actions:[],
                            readiness:{ready:true, message:'Ready'}});
  async function request(path, body) {
   if (path === '/api/state') return snapshot();
   assert.equal(path, '/api/run');
   sent.push(body);
   return {requestId:body.requestId};
  }
  const gateway = useMock ? {
   snapshot: async () => snapshot(),
   submitAction: async body => { sent.push(body); return {requestId:body.requestId}; },
  } : undefined;
  const {panel, nodes, app} = await createTestPanel(request, gateway);
  try {
   await app.refresh();
   assert.equal(await app.commands.launch('review', 'chat'), true);
   assert.equal(sent.length, 1);
   assert.match(sent[0].requestId, /^[0-9a-f-]{36}$/);
   return [nodes.get('connection').textContent, sent[0].threadId, sent[0].actionId];
  } finally {
   panel.unmount();
   app.stop();
  }
 }

 assert.deepEqual(await run(true), await run(false));
});
