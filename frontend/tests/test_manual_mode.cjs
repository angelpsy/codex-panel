const assert = require('node:assert/strict');
const {createTestPanel} = require('./panel_fixture.cjs');

(async () => {
 const {panel} = await createTestPanel();
 const chat = {id:'busy-chat', status:'busy'};
 const modes = [
  ['extra', '◆', 'High', 'gpt-6-astra', 'high'],
  ['medium', '◐', 'Medium', 'gpt-6-astra', 'medium'],
  ['light', 'ϟ', 'Light', 'gpt-6.2-sol', 'medium'],
 ];
 const buttons = () => panel.renderModes(chat, modes).children;
 assert.equal(buttons().length, 3);
 assert.ok(buttons().every(button => !button.disabled));
 panel.ui.modeSwitch = true;
 assert.ok(buttons().every(button => button.disabled));
 panel.ui.modeSwitch = false;
 panel.ui.online = false;
 assert.ok(buttons().every(button => button.disabled));
 console.log('Mode buttons: busy chat enabled, switching and offline disabled');
})().catch(e => {console.error(e); process.exitCode = 1;});
