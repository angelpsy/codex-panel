import {GatewayErrorReason} from './gateway.mjs';
import {createPanelStore} from './store.mjs';
import {createPanelSynchronizer} from './synchronizer.mjs';

/** Application state and request identity. No DOM or HTTP implementation. */
function makeId(){let b=crypto.getRandomValues(new Uint8Array(16));b[6]=(b[6]&15)|64;b[8]=(b[8]&63)|128;let h=[...b].map(v=>v.toString(16).padStart(2,'0')).join('');return h.slice(0,8)+'-'+h.slice(8,12)+'-'+h.slice(12,16)+'-'+h.slice(16,20)+'-'+h.slice(20)}
export function createCommands(gateway, newId = makeId) {
 const pending = new Map();
 return {
  async launch(actionId, threadId, changeModel = true) {
   const key = threadId + '/' + actionId + '/' + changeModel;
   const previous = pending.get(key);
   if (previous?.sending) return false;
   const body = previous?.body ?? {threadId, actionId, requestId:newId(), ...(changeModel ? {} : {changeModel:false})};
   pending.set(key, {body, sending:true});
   try {
    await gateway.submitAction(body);
    pending.delete(key);
    return true;
   } catch (error) {
    pending.set(key, {body, sending:false});
    throw error;
   }
  },
 };
}

/** Application commands and request details. No knowledge of fetch, URLs or DOM. */
/** @param {{gateway: import('./gateway.mjs').PanelGateway, credentials?: {clear(): void}, store?: ReturnType<typeof createPanelStore>, timers?: object}} options */
export function createPanelApplication({gateway, credentials, store = createPanelStore(), timers}) {
 const sync = createPanelSynchronizer(gateway, store, timers);
 const actions = createCommands(gateway);
 const detailsCache = new Map();

 async function command(effect, {success, onError, refresh = true, refreshOnError = false} = {}) {
  const valid = sync.scope();
  if (!valid()) return false;
  try {
   const result = await effect();
   if (!valid() || result === false) return false;
   (success ?? (() => store.setError('')))(result);
   if (refresh) await sync.refreshAfterMutation();
   return valid();
  } catch (error) {
   if (!valid()) return false;
   (onError ?? store.commandError)(error);
   if (refreshOnError) await sync.refresh();
   return false;
  }
 }
 const commands = {
  launch: (actionId, threadId, changeModel = true) => command(() => actions.launch(actionId, threadId, changeModel), {
   onError:error => store.commandError(error, ' · При повторе используется тот же запрос.'),
  }),
  cancel: target => command(() => gateway.cancelAction(target), {refreshOnError:true}),
  recheck: target => command(() => gateway.recheckAction(target), {
   refreshOnError:true,
   success:result => store.setError(result?.outcome === 'unknown' ? 'Desktop пока не подтвердил исход запроса.' : ''),
  }),
  open: threadId => command(() => gateway.openChat(threadId), {refresh:false, success:() => {}}),
  releasePause: threadId => command(() => gateway.releasePause(threadId), {refreshOnError:true}),
  retry: threadId => command(() => gateway.retryPending(threadId), {
   success:result => store.setError(result?.message || ''),
  }),
  clear: threadId => command(() => gateway.clearPending(threadId), {
   success:result => store.setError(result?.message || ''),
  }),
  pin: (threadId, pinned) => command(() => gateway.setPinned(threadId, pinned)),
  async mode(threadId, mode) {
   const valid = sync.scope();
   if (!valid() || store.state.ui.modeSwitch) return false;
   store.modeSwitch(true);
   store.setError('');
   try {
    return await command(() => gateway.setMode(threadId, mode), {refresh:false});
   } finally {
    if (valid()) await sync.refreshAfterMutation();
    if (valid()) store.modeSwitch(false);
   }
  },
  pair: code => command(() => gateway.pair(code), {
   success() { credentials?.clear(); store.setError(''); },
  }),
  retainDetails(ids) {
   for (const id of detailsCache.keys()) if (!ids.has(id)) detailsCache.delete(id);
  },
  async prompt(requestId) {
   const valid = sync.scope();
   if (!valid()) return undefined;
   let result = detailsCache.get(requestId);
   if (!result) {
    result = Promise.resolve().then(() => valid() ? gateway.requestDetails(requestId) : undefined);
    detailsCache.set(requestId, result);
   }
   try {
    const detail = await result;
    return valid() ? detail?.prompt : undefined;
   } catch (error) {
    if (detailsCache.get(requestId) === result) detailsCache.delete(requestId);
    if (!valid()) return undefined;
    if (error.reason === GatewayErrorReason.AUTHENTICATION_REQUIRED) {
     store.requireLogin();
    }
    throw error;
   }
  },
 };
 return {
  store,
  commands,
  start:sync.start,
  stop() {
   sync.stop();
   detailsCache.clear();
   store.modeSwitch(false, false);
  },
  refresh:sync.refresh,
 };
}
