'use strict';

const assert = require('node:assert/strict');

function deferred() {
 let resolve;
 const promise = new Promise(done => { resolve = done; });
 return {promise, resolve};
}

(async () => {
 const {createPanelApplication} = await import('../src/application/panel.mjs');
 const pendingSnapshot = deferred();
 const modeChange = deferred();
 const modeCalls = [];
 const busy = mode => ({apiVersion:3, chats:[{id:'busy', status:'busy', mode}]});
 let nextSnapshot = busy('medium');
 let snapshotReads = 0;
 let credentialsCleared = 0;
 let promptReads = 0;
 const unauthorized = Object.assign(new Error('Нужно подключить телефон'), {reason:'authentication_required'});
 const app = createPanelApplication({
  gateway:{
   snapshot() { snapshotReads++; return nextSnapshot; },
   setMode(threadId, mode) { modeCalls.push([threadId, mode]); return modeChange.promise; },
   requestDetails() {
    if (++promptReads === 1) throw new Error('Временно недоступно');
    return {prompt:'Промпт действия'};
   },
   pair(code) { if (code !== '12345678') throw unauthorized; },
  },
  credentials:{clear() { credentialsCleared++; }},
  timers:{setTimer:() => 1, clearTimer:() => {}},
 });
 const {commands, store} = app;
 await app.start();
 const observedModes = [];
 const unsubscribe = store.subscribe((state, update) => {
  if (update === 'snapshot') observedModes.push(state.snapshot.chats[0].mode);
 });

 nextSnapshot = pendingSnapshot.promise;
 const inFlight = app.refresh();
 await Promise.resolve();
 const change = commands.mode('busy', 'extra');
 assert.equal(await commands.mode('busy', 'light'), false);
 assert.deepEqual(modeCalls, [['busy','extra']]);
 assert.equal(store.state.ui.modeSwitch, true);
 nextSnapshot = busy('extra');
 modeChange.resolve();
 pendingSnapshot.resolve(busy('medium'));
 await inFlight;
 assert.equal(await change, true);
 assert.deepEqual(observedModes, ['medium','extra']);
 assert.equal(snapshotReads, 3);
 assert.equal(store.state.ui.modeSwitch, false);

 await assert.rejects(commands.prompt('request'), /Временно недоступно/);
 assert.deepEqual(await Promise.all([commands.prompt('request'), commands.prompt('request')]),
  ['Промпт действия', 'Промпт действия']);
 assert.equal(promptReads, 2);
 commands.retainDetails(new Set());
 await commands.prompt('request');
 assert.equal(promptReads, 3);

 assert.equal(await commands.pair('00000000'), false);
 assert.equal(store.state.login, true);
 assert.equal(credentialsCleared, 0);
 assert.equal(await commands.pair('12345678'), true);
 assert.equal(store.state.login, false);
 assert.equal(credentialsCleared, 1);
 unsubscribe();
 app.stop();
 console.log('Panel application checks passed');
})().catch(error => {
 console.error(error);
 process.exitCode = 1;
});
