import {createPanelView} from './view/panel.mjs';
import {createPanelApplication} from './application/panel.mjs';
import {createTransport, createPanelGateway} from './adapters/http.mjs';
import {createBrowserCredentials, createFullscreen, subscribeRefresh} from './adapters/browser.mjs';

export function mountPanel({browser, document, gateway, credentials}) {
 const app = createPanelApplication({gateway, credentials});
 const view = createPanelView({document, window:browser, fullscreen:createFullscreen(document),
                               store:app.store, commands:app.commands});
 const mount = () => {
  credentials?.load();
  view.mount();
  app.start(refresh => subscribeRefresh(browser, document, refresh));
 };
 const unmount = () => { view.unmount(); app.stop(); };
 const resume = event => { if (event.persisted) mount(); };
 browser.addEventListener('pagehide', unmount);
 browser.addEventListener('pageshow', resume);
 mount();
 return () => {
  unmount();
  browser.removeEventListener('pagehide', unmount);
  browser.removeEventListener('pageshow', resume);
 };
}

if (typeof window !== 'undefined' && typeof document !== 'undefined') {
 const credentials = createBrowserCredentials(window);
 mountPanel({browser:window, document, credentials, gateway:createPanelGateway(createTransport(credentials))});
}
