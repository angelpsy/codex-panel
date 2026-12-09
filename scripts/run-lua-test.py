#!/usr/bin/env python3
"""Run one Lua test with LuaSkin when a standalone Lua is unavailable."""
import ctypes
import os
from pathlib import Path
import sys


DEFAULT_LIBRARY = Path(
    '/Applications/Hammerspoon.app/Contents/Frameworks/LuaSkin.framework/Versions/Current/LuaSkin'
)


def main(path):
    library = os.environ.get('PANEL_TEST_LUASKIN', DEFAULT_LIBRARY)
    try:
        lua = ctypes.CDLL(str(library))
    except OSError as error:
        print(f'Install a standalone lua or set PANEL_TEST_LUASKIN: {error}', file=sys.stderr)
        return 1

    state_type = ctypes.c_void_p
    lua.luaL_newstate.argtypes = []
    lua.luaL_newstate.restype = state_type
    lua.luaL_openlibs.argtypes = [state_type]
    lua.luaL_loadfilex.argtypes = [state_type, ctypes.c_char_p, ctypes.c_char_p]
    lua.lua_pcallk.argtypes = [state_type, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             ctypes.c_ssize_t, ctypes.c_void_p]
    lua.lua_tolstring.argtypes = [state_type, ctypes.c_int, ctypes.c_void_p]
    lua.lua_tolstring.restype = ctypes.c_char_p
    lua.lua_close.argtypes = [state_type]

    state = lua.luaL_newstate()
    if not state:
        print('Failed to allocate Lua state', file=sys.stderr)
        return 1
    try:
        lua.luaL_openlibs(state)
        code = (lua.luaL_loadfilex(state, os.fsencode(path), None)
                or lua.lua_pcallk(state, 0, 0, 0, 0, None))
        if code:
            message = lua.lua_tolstring(state, -1, None)
            print(message.decode(errors='replace') if message else f'Lua error {code}', file=sys.stderr)
        return code
    finally:
        lua.lua_close(state)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
