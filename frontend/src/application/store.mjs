import {GatewayErrorReason} from './gateway.mjs';

/** The last server snapshot and local command state. The view subscribes to changes. */
export function createPanelStore() {
 const state = {
  snapshot:null, connectedAt:null, disconnected:false, login:false, error:'',
  ui:{online:false, modeSwitch:false},
 };
 const listeners = new Set();
 let dependencyNotice = false;
 const notify = update => listeners.forEach(listener => listener(state, update));
 function setError(value) {
  state.error = value;
  notify('feedback');
 }
 function commandError(error, suffix = '') {
  if (error.reason === GatewayErrorReason.AUTHENTICATION_REQUIRED) state.login = true;
  setError(error.message + suffix);
 }
 return {
  state,
  subscribe(listener) {
   listeners.add(listener);
   return () => listeners.delete(listener);
  },
  setError,
  commandError,
  requireLogin() { state.login = true; notify('feedback'); },
  modeSwitch(active, render = true) {
   state.ui.modeSwitch = active;
   if (render) notify('mode');
  },
  receive(snapshot, now) {
   state.snapshot = snapshot;
   state.connectedAt = now;
   state.disconnected = false;
   state.login = false;
   state.ui.online = snapshot.dataReady !== false && snapshot.readiness?.ready !== false;
   if (snapshot.dataReady === false) {
    dependencyNotice = true;
    state.error = 'Данные Codex пока недоступны. Панель повторит проверку автоматически.' +
     (snapshot.lastUpdatedAt ? ' Показаны последние известные данные.' : '');
   } else if (dependencyNotice) {
    dependencyNotice = false;
    state.error = '';
   }
   notify('snapshot');
  },
  disconnected(error) {
   state.disconnected = dependencyNotice = true;
   state.ui.online = false;
   if (error.reason === GatewayErrorReason.AUTHENTICATION_REQUIRED) state.login = true;
   state.error = error.message;
   notify('connection');
  },
 };
}
