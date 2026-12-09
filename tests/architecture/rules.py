"""Executable dependency rules for the packaged backend."""
import ast

# Every application implementation has an explicit owner. Adding a source file
# requires deciding which module owns its rules and state.
CORE = ('panel.modules.', 'panel.entry.')
PUBLIC = {
    'panel.modules.access.application', 'panel.modules.actions.application',
    'panel.modules.chats.application', 'panel.entry.api', 'panel.entry.commands',
    'panel.modules.execution.application.execution',
    'panel.modules.execution.application.execution_ports',
    'panel.modules.execution.application.step_store',
    'panel.modules.execution.application.storage',
    'panel.modules.shared.clock', 'panel.modules.shared.interrupts',
}
ALLOWED_OWNERS = {
    'execution': {'execution', 'actions', 'chats', 'shared'},
    'actions': {'actions', 'shared'}, 'chats': {'chats', 'shared'},
    'access': {'access', 'shared'}, 'shared': {'shared'},
    'entry': {'entry', 'execution', 'actions', 'chats', 'access', 'shared'},
}


def owner(module):
    if module.startswith('panel.entry.'):
        return 'entry'
    if module.startswith('panel.modules.'):
        return module.split('.')[2]
    return None


def is_domain(module):
    return '.domain.' in module or module in {
        'panel.modules.actions.actions', 'panel.modules.shared.profile',
        'panel.modules.shared.errors', 'panel.modules.shared.identifiers',
    }


def imports(module, source, modules):
    """Resolve absolute, relative and `from package import module` forms."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, (), node.lineno
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ''
            if node.level:
                is_package = any(name.startswith(module + '.') for name in modules)
                package = module.split('.') if is_package else module.split('.')[:-1]
                if node.level > 1:
                    package = package[:-(node.level - 1)]
                base = '.'.join(package + ([base] if base else []))
            for alias in node.names:
                candidate = base + '.' + alias.name
                if candidate in modules:
                    yield candidate, (), node.lineno
                else:
                    yield base, (alias.name,), node.lineno


def exports(source):
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '__all__' for t in node.targets):
            return set(ast.literal_eval(node.value))
    return None


def violations(sources):
    errors = []
    read_types = {'Snapshot', 'CatalogEntry', 'DependencyError', 'Mode', 'PanelContent',
                  'Readiness', 'RunSummary', 'DesktopFreshness', 'DesktopSample',
                  'CommandAvailability', 'PanelCapability', 'UnavailableReason'}
    pure = {'dataclasses', 'typing', 'uuid', 'enum', 'collections', '__future__'}
    for module, source in sources.items():
        module_owner = owner(module)
        if module_owner and module_owner not in ALLOWED_OWNERS:
            errors.append(f'{module}: module owner is missing')
        is_runtime = module.startswith('panel.runtime')
        is_core = module.startswith(CORE)
        if is_core or is_runtime:
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Call) and (
                    isinstance(node.func, ast.Name) and node.func.id in ('__import__', 'exec', 'eval', 'open')
                    or isinstance(node.func, ast.Attribute) and node.func.attr in ('import_module', 'exec_module')
                ):
                    errors.append(f'{module}:{node.lineno}: dynamic dependency bypass')
        for target, names, line in imports(module, source, sources):
            prefix = f'{module}:{line} -> {target}'
            if is_runtime and target in sources and not (
                target.startswith('panel.runtime.') or target == 'panel.modules.shared.interrupts'
            ):
                errors.append(prefix + ': runtime may not assemble adapters or read projections')
            if target.startswith('panel.bootstrap.') and not module.startswith('panel.bootstrap.'):
                errors.append(prefix + ': composition root is not a dependency')
            if target in {'server', 'pairing', 'cancellation'}:
                errors.append(prefix + ': do not import a checkout launcher')
            if is_core:
                if not target.startswith(CORE) and target.split('.')[0] not in pure:
                    errors.append(prefix + ': infrastructure is outside the core')
                if is_domain(module) and target.startswith(CORE) and not is_domain(target):
                    errors.append(prefix + ': domain may only import domain values')
            if not target.startswith(CORE):
                continue
            target_owner = owner(target)
            same_owner = module_owner is not None and module_owner == target_owner
            if module_owner in ALLOWED_OWNERS and target_owner not in ALLOWED_OWNERS[module_owner]:
                errors.append(prefix + ': forbidden module dependency')
            if not same_owner and target not in PUBLIC and not is_domain(target):
                errors.append(prefix + ': private application implementation')
            if not same_owner and target in sources and target in PUBLIC:
                public_names = exports(sources[target])
                if '*' in names or (public_names is not None and not set(names) <= public_names):
                    errors.append(prefix + ': nonpublic symbol')
            if module.startswith('panel.presentation.') and not (
                is_domain(target) or target == 'panel.entry.api' and set(names) <= read_types
            ):
                errors.append(prefix + ': presentation consumes read contracts only')
    return errors


def cycles(sources):
    """Core dependency cycles, independently of Python's incidental import order."""
    graph = {module: {target for target, _, _ in imports(module, text, sources) if target in sources}
             for module, text in sources.items()}
    done, active, found = set(), [], []
    def visit(module):
        if module in active:
            found.append(' -> '.join(active[active.index(module):] + [module]))
            return
        if module in done:
            return
        active.append(module)
        for target in sorted(graph[module]): visit(target)
        active.pop()
        done.add(module)
    for module in sorted(graph): visit(module)
    return found
