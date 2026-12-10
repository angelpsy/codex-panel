"""Allowlisted files of the standalone web client."""

ASSETS = {
    '/': 'index.html',
    **{f'/{path}': path for path in (
        'bootstrap.mjs', 'view/panel.mjs', 'view/request-dialog.mjs', 'domain/action-status.mjs',
        'application/panel.mjs', 'application/gateway.mjs', 'application/store.mjs',
        'application/synchronizer.mjs', 'adapters/http.mjs', 'adapters/browser.mjs',
    )},
}
COMPATIBLE_ASSETS = {
    '/panel.mjs': "export * from '/view/panel.mjs';",
    '/state.mjs': """export * from '/application/panel.mjs';
export * from '/application/store.mjs';
export * from '/application/synchronizer.mjs';
export * from '/domain/action-status.mjs';""",
    '/transport.mjs': """export * from '/adapters/http.mjs';
export {createBrowserCredentials} from '/adapters/browser.mjs';""",
}
def static_asset(directory, path):
    if path in COMPATIBLE_ASSETS:
        return COMPATIBLE_ASSETS[path].encode(), 'text/javascript; charset=utf-8'
    name = ASSETS.get(path)
    if name is None:
        return None
    mime = 'text/html' if path == '/' else 'text/javascript'
    return (directory / name).read_bytes(), mime + '; charset=utf-8'
