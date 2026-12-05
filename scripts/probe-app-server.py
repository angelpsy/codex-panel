#!/usr/bin/env python3
"""Read-only daemon probe. Dependency: websockets==15.0.1."""
import asyncio
import json
import os
from pathlib import Path
from websockets.asyncio.client import unix_connect

THREAD_ID = 'e3e18448-3cb9-524b-a4d9-76ee58835acd'

async def main():
    home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))
    socket = home / 'app-server-control/app-server-control.sock'
    async with unix_connect(str(socket), uri='ws://localhost/rpc', open_timeout=10) as ws:
        sequence = 0
        async def request(method, params):
            nonlocal sequence
            sequence += 1
            await ws.send(json.dumps({'id': sequence, 'method': method, 'params': params}))
            async def response():
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get('id') == sequence:
                        if 'error' in msg:
                            raise RuntimeError(json.dumps(msg['error']))
                        return msg['result']
                raise RuntimeError('Connection closed')
            return await asyncio.wait_for(response(), 20)
        result = await request('initialize', {'clientInfo': {'name': 'codex_panel_probe', 'version': '0.1.0'}, 'capabilities': {'experimentalApi': True}})
        print(json.dumps({'initialize': result}, ensure_ascii=False), flush=True)
        await ws.send(json.dumps({'method': 'initialized'}))
        result = await request('thread/read', {'threadId': THREAD_ID, 'includeTurns': False})
        thread = result['thread']
        print(json.dumps({'thread': {key: thread.get(key) for key in ['id', 'name', 'status']}}, ensure_ascii=False), flush=True)
        result = await request('thread/loaded/list', {})
        print(json.dumps({'loadedThreadIds': result}, ensure_ascii=False), flush=True)

if __name__ == '__main__':
    asyncio.run(main())
