"""Turn-local evidence for command retries. Never execute recorded source."""
import ast
import re


def _scope(path):
    return str(path or '').replace('\\', '/').rstrip('/')


def _browser_check(source, error=None):
    """Recognize a narrow local-page guard rewritten as an asserted positive check.

    Unsupported expressions stay unresolved. Compare setup and every predicate,
    not just the error label, page, or command's working directory.
    """
    if not isinstance(source, str) or len(source) > 64000:
        return None
    try:
        tree = ast.parse(source)
    except (ValueError, SyntaxError, RecursionError):
        return None
    body = tree.body
    if body and isinstance(body[-1], ast.With):
        body = body[-1].body
    page = None
    for stmt in body:
        if not isinstance(stmt, (ast.Expr, ast.Assert)):
            continue
        expr = stmt.test if isinstance(stmt, ast.Assert) else stmt.value
        if not isinstance(expr, ast.Call):
            continue
        if error and isinstance(expr.func, ast.Name) and expr.func.id == 'print' and expr.args:
            expr = expr.args[0]
        if not isinstance(expr, ast.Call) or not isinstance(expr.func, ast.Attribute) or len(expr.args) != 1:
            continue
        if not isinstance(expr.func.value, ast.Name):
            continue
        owner = expr.func.value.id
        arg = expr.args[0]
        if expr.func.attr == 'goto':
            try:
                destination = ast.unparse(arg)
            except RecursionError:
                return None
            match = re.fullmatch(r"Path\((?:__file__\)\.with_name\()?'([^'/\\]+)'\)\.resolve\(\)\.as_uri\(\)", destination)
            page = (owner, match[1]) if match else None
            continue
        if not page or page[0] != owner or expr.func.attr != 'evaluate' or not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
            continue
        # Never collapse distinct string literals into the same test.
        js = re.sub(r"'[^']*'|\"[^\"]*\"|\s+", lambda m: '' if m[0].isspace() else m[0], arg.value)
        if error:
            guard = re.match(r"\(\)=>\{([^{}]*?;)if\(([^{};]+?)\)throw(?:new)?Error\(['\"]([^'\"]+)['\"]\)", js)
            if not guard or guard[3] != error or '&&' in guard[2]:
                continue
            inverse = {'!==': '===', '===': '!==', '<=': '>', '>=': '<'}
            terms = []
            for part in guard[2].split('||'):
                if re.fullmatch(r"[\w.(),\[\]]+\.(?:some|every)\(\w+=>[\w.]+===[\w'\"]+\)", part):
                    terms.append('!' + part)
                    continue
                pieces = re.split(r'(!==|===|<=|>=)', part)
                if len(pieces) == 3:
                    terms.append(pieces[0] + inverse[pieces[1]] + pieces[2])
                elif len(pieces) == 1 and re.fullmatch(r'[\w.(),\[\]]+', part):
                    terms.append('!' + part)
                else:
                    return None
            return page[1], guard[1], '&&'.join(terms)
        if isinstance(stmt, ast.Assert):
            check = re.fullmatch(r'\(\)=>\{([^{}]*?;)return([^{};]+);?\}', js)
            if check:
                return page[1], check[1], check[2]
    return None


class CommandVerification:
    def __init__(self):
        self.pending = {}
        self.sources = {}

    def invalidate_sources(self):
        self.sources.clear()

    def clear(self):
        self.pending.clear()
        self.invalidate_sources()

    def failure(self, key, args, details):
        self.pending.pop(key, None)
        cmd = args.get('command')
        cwd = args.get('working_dir') or args.get('cwd') or ''
        if (not isinstance(cmd, str) or not cwd or type(details.get('exit_code')) is not int
                or not details['exit_code'] or details.get('expected_exit_code', 0) != 0
                or details.get('applied') or details.get('write_state') or details.get('side_effects')
                or args.get('background') or args.get('dry_run')):
            return
        marker = None
        inline = re.fullmatch(r"@'\r?\n(.*)\r?\n'@\s*\|\s*python -", cmd.strip(), re.S)
        error = re.search(r'Page\.evaluate: Error: (\S+)', str(details.get('stderr', '')))
        if inline and error:
            marker = _browser_check(inline[1], error[1])
        self.pending[key] = (cmd, cwd, marker)

    def success(self, name, args, data, outer):
        if not self.pending or not isinstance(data, dict) or not isinstance(args, dict):
            return []
        if any(d.get(k) for d in (args, outer, data) for k in ('dry_run', 'skipped', 'background')):
            return []
        path = _scope(data.get('path') or args.get('path'))
        if name == 'create_file' and data.get('created') is True and path.endswith('.py'):
            self.sources[path] = _browser_check(args.get('content'))
            return []
        if name != 'run_command':
            self.sources.pop(path, None)
            return []
        sources, self.sources = self.sources, {}
        if type(data.get('exit_code')) is not int or data['exit_code'] != 0:
            return []
        cwd = args.get('working_dir') or args.get('cwd') or ''
        cmd = args.get('command') or ''
        if not isinstance(cmd, str) or (data.get('cwd') and _scope(data['cwd']) != _scope(cwd)):
            return []
        script = re.fullmatch(r'python(?:\.exe)?\s+([\w.-]+\.py)', cmd.strip())
        check = sources.get(_scope(cwd) + '/' + script[1]) if script else None
        resolved = []
        for key, (original, directory, marker) in list(self.pending.items()):
            if directory == cwd and (original == cmd or (marker and marker == check)):
                resolved.append((key, ('run_command', original, directory)))
                del self.pending[key]
        return resolved
