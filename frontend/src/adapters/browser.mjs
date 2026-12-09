export function createBrowserCredentials(browser) {
 let token = '';
 return {
  getToken: () => token,
  load() {
   token = browser.location.hash.slice(1) || browser.sessionStorage.getItem('panel-key') || '';
   browser.history.replaceState(null, '', browser.location.pathname);
   if (token) browser.sessionStorage.setItem('panel-key', token);
  },
  clear() {
   token = '';
   browser.sessionStorage.removeItem('panel-key');
  },
 };
}

export function subscribeRefresh(browser, document, refresh) {
 const visible = () => { if (!document.hidden) refresh(); };
 document.addEventListener('visibilitychange', visible);
 browser.addEventListener('online', refresh);
 return () => {
  document.removeEventListener('visibilitychange', visible);
  browser.removeEventListener('online', refresh);
 };
}

export function createFullscreen(document) {
 const element = () => document.fullscreenElement || document.webkitFullscreenElement;
 return {
  active: () => Boolean(element()),
  async toggle() {
   if (element()) {
    const exit = document.exitFullscreen || document.webkitExitFullscreen;
    await exit.call(document);
   } else {
    const root = document.documentElement;
    const enter = root.requestFullscreen || root.webkitRequestFullscreen;
    if (!enter) return false;
    await enter.call(root);
   }
   return true;
  },
  subscribe(listener) {
   document.addEventListener('fullscreenchange', listener);
   document.addEventListener('webkitfullscreenchange', listener);
   return () => {
    document.removeEventListener('fullscreenchange', listener);
    document.removeEventListener('webkitfullscreenchange', listener);
   };
  },
 };
}
