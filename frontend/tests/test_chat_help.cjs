const assert = require('node:assert/strict');
const {createTestPanel} = require('./panel_fixture.cjs');

(async () => {
 const {panel:ctx, nodes} = await createTestPanel();
 ctx.renderModelHelp({id:'chat',model:'Luna',reasoning_effort:'low'});
 let button=nodes.get('help-chat'),popup=nodes.get('help-popup-chat');
 assert.equal(popup.hidden,true);button.onclick();assert.equal(popup.hidden,false);assert.equal(button.attrs['aria-expanded'],'true');
 ctx.renderModelHelp({id:'chat',model:'Luna',reasoning_effort:'low'});
 button=nodes.get('help-chat');popup=nodes.get('help-popup-chat');assert.equal(popup.hidden,false);
 ctx.closeChatHelp();assert.equal(popup.hidden,true);assert.equal(button.attrs['aria-expanded'],'false');
 console.log('Chat help: tap toggle, refresh persistence and close passed');
})().catch(e => {console.error(e); process.exitCode = 1;});
