"""Read the app's registered menu and keys without booting an audio session."""
import ast
import json
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
commands = []
for filename, method in [('vori/ui.py', '_register_builtins'), ('vori/session.py', '_register_commands')]:
    tree = ast.parse((repo / filename).read_text())
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == method]
    if len(functions) != 1:
        raise ValueError(f'Cannot resolve command registry: {filename}:{method}')
    for node in ast.walk(functions[0]):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or node.func.attr != 'register':
            continue
        name = ast.literal_eval(node.args[0])
        fields = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords if kw.arg in ('what', 'args', 'group', 'aliases')}
        commands.append({'name': name, 'what': fields['what'], 'args': fields.get('args', ''), 'group': fields.get('group', 'session')})
if len(commands) < 20 or len({c['name'] for c in commands}) != len(commands):
    raise ValueError('Incomplete or duplicate menu commands')

values = {}
def literal(node):
    if isinstance(node, ast.Name): return values[node.id]
    if isinstance(node, (ast.Tuple, ast.List)): return [literal(n) for n in node.elts]
    return ast.literal_eval(node)
for node in ast.parse((repo / 'vori/ui.py').read_text()).body:
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in ('EXIT', 'MUTE_KEY', 'PAUSE_KEY', 'PANIC_KEY', 'KEYS'):
                values[target.id] = literal(node.value)
if not values.get('KEYS'): raise ValueError('Missing advertised keyboard bindings')
fallbacks = []
for node in ast.walk(ast.parse((repo / 'vori/state/settingspen.py').read_text())):
    if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == 'keyboard':
        fallbacks = [[item['keys'], item['action'] + ' (function-key alternative)'] for item in ast.literal_eval(node.value)]
print(json.dumps({'commands': commands, 'shortcuts': values['KEYS'] + fallbacks}, ensure_ascii=False))
