async function createTestPanel(request = async () => ({})) {
 const {createPanel} = await import('../src/web/panel.mjs');
 const nodes = new Map();
 const document = {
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
   setAttribute(key, value) { this.attrs[key] = value; },
   get classList() { return {add:cls => this.classes.add(cls)}; },
   set id(value) { this._id = value; nodes.set(value, this); },
   get id() { return this._id; },
  };
 }
 const panel = createPanel({document, request, confirm:() => false});
 panel.ui.online = true;
 return {panel, nodes};
}

module.exports = {createTestPanel};
