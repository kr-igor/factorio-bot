"""The language gate for Claude's layout scripts: an AST allowlist (stdlib only).

Used twice: by the companion (planning/script.py) to refuse a script early with a line number,
without running it (ast.parse only), and by the sandbox child (child.py) again just before it
compiles the script. This file must stay stdlib-only and import nothing from `autopilot`: the
child loads it by path inside the sandbox.

The gate is one layer of five, not the boundary (the boundary is the Seatbelt profile). It
refuses:
- imports other than `math`, `itertools` and `plankit` (as `import x`, `import x as y` or
  `from x import names`; no star imports, no relative imports);
- attribute names starting with `_`, the frame, code and traceback attributes that don't, and
  `format` / `format_map` (format strings can walk attributes);
- the name `__builtins__` and every name starting with `__`, except dunder method names defined
  directly in a class body;
- every node type outside the plain-Python allowlist (no async, await, yield, with, global
  statements in a class, class keywords such as metaclass=).
"""
from __future__ import annotations

import ast

ALLOWED_IMPORTS = frozenset({"math", "itertools", "plankit"})

# Attribute names refused although they don't start with "_": frames, code objects, tracebacks,
# generator / coroutine internals, and the string formatting methods.
DENIED_ATTRIBUTES = frozenset({
    "gi_frame", "gi_code", "gi_yieldfrom", "gi_running", "gi_suspended",
    "cr_frame", "cr_code", "cr_await", "cr_origin", "cr_running", "cr_suspended",
    "ag_frame", "ag_code", "ag_await", "ag_running",
    "f_globals", "f_locals", "f_builtins", "f_back", "f_code", "f_trace", "f_lasti",
    "f_lineno", "f_trace_lines", "f_trace_opcodes",
    "tb_frame", "tb_next", "tb_lasti", "tb_lineno",
    "format", "format_map",
    "mro",
})
DENIED_ATTRIBUTE_PREFIXES = ("_", "co_")

_ALLOWED_NODES = frozenset({
    # module and statements
    ast.Module, ast.FunctionDef, ast.ClassDef, ast.Return, ast.Delete, ast.Assign,
    ast.AugAssign, ast.AnnAssign, ast.For, ast.While, ast.If, ast.Raise, ast.Try,
    ast.Assert, ast.Import, ast.ImportFrom, ast.Nonlocal, ast.Global, ast.Expr, ast.Pass,
    ast.Break, ast.Continue,
    # expressions
    ast.BoolOp, ast.NamedExpr, ast.BinOp, ast.UnaryOp, ast.Lambda, ast.IfExp, ast.Dict,
    ast.Set, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Compare,
    ast.Call, ast.FormattedValue, ast.JoinedStr, ast.Constant, ast.Attribute, ast.Subscript,
    ast.Starred, ast.Name, ast.List, ast.Tuple, ast.Slice,
    # pattern matching
    ast.Match, ast.match_case, ast.MatchValue, ast.MatchSingleton, ast.MatchSequence,
    ast.MatchMapping, ast.MatchClass, ast.MatchStar, ast.MatchAs, ast.MatchOr,
    # contexts, operators and helpers
    ast.Load, ast.Store, ast.Del,
    ast.And, ast.Or,
    ast.Add, ast.Sub, ast.Mult, ast.MatMult, ast.Div, ast.Mod, ast.Pow, ast.LShift,
    ast.RShift, ast.BitOr, ast.BitXor, ast.BitAnd, ast.FloorDiv,
    ast.Invert, ast.Not, ast.UAdd, ast.USub,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot, ast.In, ast.NotIn,
    ast.comprehension, ast.ExceptHandler, ast.arguments, ast.arg, ast.keyword, ast.alias,
})


class GateError(Exception):
    """The gate refused the script: `line` (1-based, or None) and a short reason."""

    def __init__(self, reason: str, line: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.line = line


def _is_dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


def _attr_denied(name: str) -> bool:
    return name.startswith(DENIED_ATTRIBUTE_PREFIXES) or name in DENIED_ATTRIBUTES


def _check_name(name: str, node: ast.AST, what: str) -> None:
    if name == "__builtins__" or name.startswith("__"):
        raise GateError(f"{what} {name!r} is not allowed (names starting with '__')",
                        getattr(node, "lineno", None))


def check_tree(tree: ast.AST) -> None:
    """Raise GateError for the first refused construct of a parsed module."""
    class_methods: set[int] = set()  # ids of FunctionDefs directly in a class body
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for stmt in node.body:
                if isinstance(stmt, ast.FunctionDef):
                    class_methods.add(id(stmt))
    for node in ast.walk(tree):
        line = getattr(node, "lineno", None)
        if type(node) not in _ALLOWED_NODES:
            raise GateError(f"{type(node).__name__} is not allowed", line)
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name not in ALLOWED_IMPORTS:
                    raise GateError(f"import of {a.name!r} is not allowed (only "
                                    f"{', '.join(sorted(ALLOWED_IMPORTS))})", line)
                if a.asname is not None:
                    _check_name(a.asname, node, "name")
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_IMPORTS:
                raise GateError(f"import from {node.module!r} is not allowed (only "
                                f"{', '.join(sorted(ALLOWED_IMPORTS))})", line)
            for a in node.names:
                if a.name == "*":
                    raise GateError("star imports are not allowed", line)
                if _attr_denied(a.name):
                    raise GateError(f"importing {a.name!r} is not allowed", line)
                _check_name(a.asname or a.name, node, "name")
        elif isinstance(node, ast.Attribute):
            if _attr_denied(node.attr):
                raise GateError(f"attribute {node.attr!r} is not allowed", line)
        elif isinstance(node, ast.Name):
            _check_name(node.id, node, "name")
        elif isinstance(node, ast.FunctionDef):
            if not (id(node) in class_methods and _is_dunder(node.name)):
                _check_name(node.name, node, "function name")
        elif isinstance(node, ast.ClassDef):
            _check_name(node.name, node, "class name")
            if node.keywords:
                raise GateError("class keywords (metaclass=...) are not allowed", line)
        elif isinstance(node, ast.arg):
            _check_name(node.arg, node, "argument")
        elif isinstance(node, ast.keyword):
            if node.arg is not None:
                _check_name(node.arg, node, "keyword")
        elif isinstance(node, ast.ExceptHandler):
            if node.name is not None:
                _check_name(node.name, node, "name")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for n in node.names:
                _check_name(n, node, "name")
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)):
            if node.name is not None:
                _check_name(node.name, node, "name")
        elif isinstance(node, ast.MatchMapping):
            if node.rest is not None:
                _check_name(node.rest, node, "name")
        elif isinstance(node, ast.MatchClass):
            for a in node.kwd_attrs:
                if _attr_denied(a):
                    raise GateError(f"attribute {a!r} is not allowed", line)


def check_source(code: str, filename: str = "<script>") -> ast.Module:
    """Parse (never run) and gate a script. SyntaxError propagates; GateError on a refusal."""
    try:
        tree = ast.parse(code, filename=filename, mode="exec")
    except (RecursionError, MemoryError) as e:
        raise GateError(f"the script is nested too deeply to parse ({type(e).__name__})")
    check_tree(tree)
    return tree
