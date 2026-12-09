/** Owns one poller and rejects observations from earlier lifecycle generations. */
export function createPanelSynchronizer(gateway, store, {
 now = () => new Date(),
 setTimer = (callback, interval) => setInterval(callback, interval),
 clearTimer = timer => clearInterval(timer),
} = {}) {
 let generation = 0;
 let enabled = true;
 let flight;
 let timer;
 let unsubscribe;
 const scope = () => {
  const current = generation;
  return () => enabled && current === generation;
 };
 function refresh() {
  if (!enabled) return Promise.resolve();
  if (flight) return flight.promise;
  const valid = scope();
  const current = {};
  flight = current;
  current.promise = Promise.resolve().then(() => valid() ? gateway.snapshot() : undefined).then(next => {
   if (!valid()) return;
   store.receive(next, now());
  }).catch(error => {
   if (valid()) store.disconnected(error);
  }).finally(() => {
   if (flight === current) flight = undefined;
  });
  return current.promise;
 }
 async function refreshAfterMutation() {
  const valid = scope();
  if (flight) await flight.promise;
  if (valid()) await refresh();
 }
 function stop() {
  enabled = false;
  generation++;
  flight = undefined;
  if (timer !== undefined) clearTimer(timer);
  timer = undefined;
  unsubscribe?.();
  unsubscribe = undefined;
 }
 function start(subscribeRefresh) {
  stop();
  enabled = true;
  unsubscribe = subscribeRefresh?.(refresh);
  timer = setTimer(refresh, 5000);
  return refresh();
 }
 return {start, stop, scope, refresh, refreshAfterMutation};
}
