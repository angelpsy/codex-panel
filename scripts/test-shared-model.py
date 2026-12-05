#!/usr/bin/env python3
"""Disposable-chat model test against the shared daemon; websockets 15.0.1."""
import asyncio
import json
from pathlib import Path
from websockets.asyncio.client import unix_connect

THREAD = 'e3e18448-3cb9-524b-a4d9-76ee58835acd'
async def main():
    path = str(Path.home() / '.codex/app-server-control/app-server-control.sock')
    async with unix_connect(path, uri='ws://localhost/rpc') as ws:
        seq = 0
        notifications = []
        async def request(method, params):
            nonlocal seq
            seq += 1
            await ws.send(json.dumps({'id': seq, 'method': method, 'params': params}))
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), 30))
                if msg.get('id') == seq:
                    if 'error' in msg: raise RuntimeError(msg['error'])
                    return msg['result']
                notifications.append(msg)
        async def turn(marker, **settings):
            result = await request('turn/start', {'threadId': THREAD, 'input': [{'type': 'text', 'text': 'Technical connection test. Do not call tools or modify files. Reply exactly: '+marker}], **settings})
            tid = result['turn']['id']
            async def complete():
                while True:
                    msg = notifications.pop(0) if notifications else json.loads(await ws.recv())
                    if msg.get('method') == 'thread/settings/updated':
                        p = msg.get('params', {})
                        if p.get('threadId') == THREAD:
                            s=p.get('threadSettings',{}); print(json.dumps({'settings': {k:s.get(k) for k in ['model','effort']}}),flush=True)
                    if msg.get('method') == 'turn/completed' and msg.get('params',{}).get('turn',{}).get('id') == tid:
                        t=msg['params']['turn'];print(json.dumps({'turn':tid,'status':t['status'],'marker':marker}),flush=True)
                        if t['status'] != 'completed': raise RuntimeError(t.get('error'))
                        return
            await asyncio.wait_for(complete(), 60)
        await request('initialize', {'clientInfo': {'name':'codex_panel_model_test','version':'0.1'},'capabilities':{'experimentalApi':True}})
        await ws.send(json.dumps({'method':'initialized'}))
        original = await request('thread/resume', {'threadId':THREAD})
        if original['thread']['status']['type'] != 'idle': raise RuntimeError('Test thread is not idle')
        restore={'threadId':THREAD,'model':original['model'],'effort':original['reasoningEffort'],'collaborationMode':original['collaborationMode']}
        if restore['effort'] is None: raise RuntimeError('Null effort restoration needs separate validation')
        print(json.dumps({'original':{k:restore[k] for k in ['threadId','model','effort']}}),flush=True)
        try:
            await turn('PANEL_WS_OVERRIDE_OK',model='gpt-6.2-sol',effort='low')
        finally:
            await request('thread/settings/update',restore)
            print('Settings restored without sending a message',flush=True)
        await turn('PANEL_WS_RESTORED_OK')
        check=await request('thread/resume',{'threadId':THREAD})
        print(json.dumps({'verifiedModel':check['model'],'verifiedEffort':check['reasoningEffort']}),flush=True)
        await request('thread/unsubscribe',{'threadId':THREAD})

asyncio.run(main())
