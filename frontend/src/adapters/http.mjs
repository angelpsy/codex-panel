import {GatewayError, GatewayErrorReason} from '../application/gateway.mjs';

/** HTTP adapter. No DOM or application state. */
export function createTransport({getToken = ()=>'', fetch = globalThis.fetch} = {}) {
 return async function request(path, body) {
  const token = getToken();
  let response;
  try {
   response = await fetch(path, {
    method:body ? 'POST' : 'GET',
    headers:{...(token ? {Authorization:'Bearer '+token} : {}), ...(body ? {'Content-Type':'application/json'} : {})},
    body:body ? JSON.stringify(body) : undefined,
    signal:AbortSignal.timeout(path === '/api/mode' ? 50000 : 5000),
   });
  } catch (error) {
   const reason = error.name === 'TimeoutError' ? GatewayErrorReason.TIMEOUT : GatewayErrorReason.TRANSPORT_UNAVAILABLE;
   throw new GatewayError(reason, error.message);
  }
  let result;
  try {
   result = await response.json();
  } catch (error) {
   throw new GatewayError(GatewayErrorReason.INVALID_RESPONSE, error.message);
  }
  if (!response.ok) {
   const reason = response.status === 401 ? GatewayErrorReason.AUTHENTICATION_REQUIRED
     : response.status === 409 ? GatewayErrorReason.CONFLICT : GatewayErrorReason.REQUEST_FAILED;
   throw new GatewayError(reason, result.error);
  }
  return result;
 };
}

/** HTTP implementation of PanelGateway. Callers use panel operations instead of URLs. */
/** @returns {import('../application/gateway.mjs').PanelGateway} */
export function createPanelGateway(request) {
 return {
  async snapshot() {
   const snapshot = await request('/api/state');
   if (snapshot?.apiVersion !== 3) {
    throw new GatewayError(GatewayErrorReason.INCOMPATIBLE_SERVER,
      'Сервер панели требует перезапуска: остановите прежний mise run start и запустите его снова.');
   }
   return snapshot;
  },
  requestDetails: requestId => request('/api/request/' + encodeURIComponent(requestId)),
  submitAction: command => request('/api/run', command),
  cancelAction: ({threadId, requestId, cancelKind}) =>
   request('/api/cancel', {threadId, requestId, kind:cancelKind}),
  recheckAction: ({threadId, requestId}) => request('/api/request/recheck', {threadId, requestId}),
  openChat: threadId => request('/api/open', {threadId}),
  setMode: (threadId, mode) => request('/api/mode', {threadId, mode}),
  setPinned: (threadId, pinned) => request('/api/pin', {threadId, pinned}),
  releasePause: threadId => request('/api/queue/unpause', {threadId}),
  retryPending: threadId => request('/api/queue/retry', {threadId}),
  clearPending: threadId => request('/api/queue/clear', {threadId}),
  pair: code => request('/api/pair', {code}),
 };
}
