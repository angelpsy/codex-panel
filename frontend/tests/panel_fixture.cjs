async function createTestPanel(request = async () => ({}), gateway) {
 const {createPanelView} = await import('../src/view/panel.mjs');
 const {createPanelApplication} = await import('../src/application/panel.mjs');
 const {createPanelGateway} = await import('../src/adapters/http.mjs');
 const nodes = new Map();
 const document = {
  addEventListener(){}, removeEventListener(){},
  createElement: tag => makeElement(null, tag),
  getElementById(id) {
   if (!nodes.has(id)) nodes.set(id, makeElement(null, id));
   return nodes.get(id);
  },
 };
 function makeElement(_, tag, value = '', cls = '') {
  return {
   tag, textContent:value, children:[], attrs:{},
   classes:new Set(cls.split(' ')),
   set className(value) { this.classes = new Set(value.split(' ')); },
   get className() { return [...this.classes].join(' '); },
   append(...children) { this.children.push(...children); },
   replaceChildren(...children) { this.children = children; },
   showModal() { this.open = true; },
   close() { this.open = false; },
   focus() { document.activeElement = this; },
   setAttribute(key, value) { this.attrs[key] = value; },
   get classList() { return {add:cls => this.classes.add(cls)}; },
   set id(value) { this._id = value; nodes.set(value, this); },
   get id() { return this._id; },
  };
 }
 const app = createPanelApplication({gateway:gateway ?? createPanelGateway(request)});
 const panel = createPanelView({document, window:document, store:app.store,
  commands:app.commands, confirm:() => false});
 panel.mount();
 panel.refresh = app.refresh;
 panel.ui = app.store.state.ui;
 panel.ui.online = true;
 return {panel, nodes, app};
}

module.exports = {createTestPanel};
