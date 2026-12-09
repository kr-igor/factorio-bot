"""The sandbox child: runs one of Claude's layout scripts and writes one JSON object to stdout.

Started only by planning/script.py, as
    /usr/bin/sandbox-exec -f profile.sb <python> -s -S -B -P child.py
with an environment holding only PYTHONHASHSEED=0, LC_ALL=C and PYTHONDONTWRITEBYTECODE=1, in an
empty private working directory, in its own session. Stdlib only; it never imports anything
from `autopilot` and the companion never imports it.

Steps: read stdin (bounded) -> preload json, math, itertools, gate, plankit -> rlimits and the
recursion limit -> the audit hook -> the AST gate -> compile as `<name>` -> exec with curated
builtins -> layout(params) with print captured -> check the result is plain JSON -> one JSON
object on fd 1 -> os._exit (no interpreter teardown, so nothing of the script runs afterwards).

Input (one JSON object): {code, name, params, facts, layers: [..], limits: {cpu_soft, cpu_hard,
recursion, print_cap}, selftest?: probe path}.
Output: {status: "ok", plan, printed, printed_cut, cpu_ms[, selftest]} or
{status: "error", reason, error: {kind, message, line?, traceback?}, printed, printed_cut, cpu_ms}.
"""
import builtins as _real_builtins
import importlib.util
import itertools
import json
import math
import os
import resource
import sys
import types

MAX_STDIN = 4 * 1024 * 1024
MAX_FRAMES = 8
SOURCE_LINE_CAP = 160
MESSAGE_CAP = 600
ERROR_CAP = 2048
MAX_JSON_NODES = 200_000
MAX_JSON_DEPTH = 32
MAX_JSON_INT = 2 ** 53
FIXED_ENV = ("PYTHONHASHSEED", "LC_ALL", "PYTHONDONTWRITEBYTECODE")

HERE = os.path.dirname(__file__)  # the parent passes the real absolute path of this file


def _write_out(obj):
    data = json.dumps(obj, separators=(",", ":"), allow_nan=False).encode("utf-8")
    view = memoryview(data)
    while view:
        n = os.write(1, view)
        view = view[n:]


def _finish(obj):
    try:
        _write_out(obj)
    finally:
        os._exit(0)


def _cpu_ms():
    r = resource.getrusage(resource.RUSAGE_SELF)
    return int((r.ru_utime + r.ru_stime) * 1000)


def _load_by_path(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _public_view(mod, name):
    """A fresh module with the public, non-module attributes of `mod` (no loader, no spec)."""
    view = types.ModuleType(name)
    for k, v in vars(mod).items():
        if not k.startswith("_") and not isinstance(v, types.ModuleType):
            setattr(view, k, v)
    return view


# --- state shared with the audit hook and print -------------------------------------------------

_state = {"armed": False, "allow_exec": None, "trusted": False}
_printed = {"parts": [], "size": 0, "cut": False, "cap": 2048}


def _audit(event, args):
    if not _state["armed"] or _state["trusted"]:
        return
    if event == "exec" and _state["allow_exec"] is not None and args and \
            args[0] is _state["allow_exec"]:
        _state["allow_exec"] = None  # our one exec of the script's module code
        return
    # Armed: every audit event is refused (the plan's list - open, os.*, socket.*,
    # subprocess.*, ctypes.*, import, sys._getframe, code.__new__, function.__new__ - is a
    # subset; plain computation raises none). End the run now, so the script cannot catch it.
    _finish({"status": "error", "reason": "forbidden",
             "error": {"kind": "audit", "message": f"audit event {event!r} is not allowed"},
             "printed": "".join(_printed["parts"]), "printed_cut": _printed["cut"],
             "cpu_ms": _cpu_ms()})


def _print(*args, sep=" ", end="\n"):
    if _printed["cut"]:
        return
    s = (sep if type(sep) is str else " ").join(str(a) for a in args) + \
        (end if type(end) is str else "\n")
    room = _printed["cap"] - _printed["size"]
    if len(s) > room:
        s = s[:max(room, 0)]
        _printed["cut"] = True
    _printed["parts"].append(s)
    _printed["size"] += len(s)


_SAFE_BUILTINS = (
    "abs", "all", "any", "ascii", "bin", "bool", "callable", "chr", "classmethod", "complex",
    "dict", "divmod", "enumerate", "filter", "float", "frozenset", "hex", "int", "isinstance",
    "issubclass", "iter", "len", "list", "map", "max", "min", "next", "oct", "ord", "pow",
    "property", "range", "repr", "reversed", "round", "set", "slice", "sorted", "staticmethod",
    "str", "sum", "tuple", "zip",
    "ArithmeticError", "AssertionError", "AttributeError", "Exception", "IndexError",
    "KeyError", "LookupError", "NameError", "NotImplementedError", "OverflowError",
    "RecursionError", "RuntimeError", "StopIteration", "TypeError", "ValueError",
    "ZeroDivisionError", "NotImplemented", "Ellipsis", "True", "False", "None",
)


def _curated_builtins(modules):
    def gated_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 0 and name in modules:
            return modules[name]
        raise ImportError(f"import of {name!r} is not allowed (only "
                          f"{', '.join(sorted(modules))})")
    b = {k: getattr(_real_builtins, k) for k in _SAFE_BUILTINS}
    b["print"] = _print
    b["__import__"] = gated_import
    b["__build_class__"] = _real_builtins.__build_class__
    return b


# --- result and error shaping ----------------------------------------------------------------------

class _NotPlain(Exception):
    pass


def _check_plain(x, path, depth, budget):
    budget[0] -= 1
    if budget[0] < 0:
        raise _NotPlain("the result is too large (over 200000 values)")
    if depth > MAX_JSON_DEPTH:
        raise _NotPlain(f"{path}: nested deeper than {MAX_JSON_DEPTH}")
    t = type(x)
    if x is None or t is bool or t is str:
        return
    if t is int:
        if not -MAX_JSON_INT <= x <= MAX_JSON_INT:
            raise _NotPlain(f"{path}: integer too large for JSON")
        return
    if t is float:
        if not math.isfinite(x):
            raise _NotPlain(f"{path}: {x!r} is not a finite number")
        return
    if t is list or t is tuple:
        for i, v in enumerate(x):
            _check_plain(v, f"{path}[{i}]", depth + 1, budget)
        return
    if t is dict:
        for k, v in x.items():
            if type(k) is not str:
                raise _NotPlain(f"{path}: a key of type {type(k).__name__} (keys must be strings)")
            _check_plain(v, f"{path}.{k[:40]}", depth + 1, budget)
        return
    raise _NotPlain(f"{path}: a {t.__name__[:40]} is not JSON (use dicts, lists, numbers, "
                    f"strings, booleans and None)")


def _safe_str(e):
    try:
        s = str(e)
    except BaseException:
        s = "<the exception's message could not be produced>"
    if type(s) is not str:
        s = "<the exception's message is not a string>"
    return s[:MESSAGE_CAP]


def _script_error(e, code_lines, script_file, plankit_file):
    message = _safe_str(e)  # may run the script's own __str__: still armed
    kind = type(e).__name__[:60]
    _state["trusted"] = True  # our own traceback walk below raises restricted-attribute events
    frames = []
    innermost = None
    called = None  # the plankit function the script called (its first plankit frame)
    tb = e.__traceback__
    while tb is not None:
        f_code = tb.tb_frame.f_code
        innermost = (f_code.co_filename, f_code.co_name)
        if f_code.co_filename == script_file:
            frames.append((tb.tb_lineno, f_code.co_name))
            called = None
        elif f_code.co_filename == plankit_file and called is None:
            called = f_code.co_name
        tb = tb.tb_next
    frames = frames[-MAX_FRAMES:]
    lines = []
    for lineno, fn in frames:
        src = code_lines[lineno - 1].strip() if 0 < lineno <= len(code_lines) else ""
        lines.append(f"line {lineno}, in {fn[:60]}: {src[:SOURCE_LINE_CAP]}")
    if innermost is not None and innermost[0] == plankit_file and called:
        # plankit's messages already name the call ("entity: unknown entity name ...")
        lines.append(f"plankit.{message}" if message.startswith(f"{called}: ")
                     else f"plankit.{called[:60]}: {message}")
    err = {"kind": kind, "message": message}
    if frames:
        err["line"] = frames[-1][0]
    tb_text = "\n".join(lines)
    room = ERROR_CAP - len(kind) - len(message) - 40
    if len(tb_text) > room:
        tb_text = tb_text[-max(room, 0):]
    if tb_text:
        err["traceback"] = tb_text
    return err


def main():
    raw = sys.stdin.buffer.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        _finish({"status": "error", "reason": "bad_args",
                 "error": {"kind": "input", "message": "input over 4 MB"}, "cpu_ms": _cpu_ms()})
    msg = json.loads(raw)
    del raw
    layers = set(msg.get("layers") or ())
    limits = msg.get("limits") or {}
    code = msg["code"]
    name = msg.get("name") or "script"
    script_file = f"<{name}>"
    _printed["cap"] = int(limits.get("print_cap", 2048))

    gate = _load_by_path("gate", "gate.py")
    plankit_file = os.path.join(HERE, "plankit.py")
    plankit = _load_by_path("plankit", "plankit.py")
    loader = getattr(plankit, "_load", None)
    if loader is not None:
        loader(msg.get("facts"))
    modules = {"math": _public_view(math, "math"),
               "itertools": _public_view(itertools, "itertools"),
               "plankit": _public_view(plankit, "plankit")}
    params = msg.get("params")
    facts_dropped = msg.pop("facts", None)
    del facts_dropped

    # The parent passes exactly three variables; macOS's libSystem adds __CF_USER_TEXT_ENCODING
    # (the uid and text encoding) at process start. Leave the script nothing but the three.
    for k in list(os.environ):
        if k not in FIXED_ENV:
            del os.environ[k]

    selftest = {}
    probe = msg.get("selftest")
    if probe:
        try:
            with open(probe, "w") as fh:
                fh.write("x")
            selftest["write_denied"] = False
        except OSError:
            selftest["write_denied"] = True

    if "rlimits" in layers:
        cpu_soft = int(limits.get("cpu_soft", 2))
        cpu_hard = int(limits.get("cpu_hard", 3))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_soft, cpu_hard))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))
        top = 2
        for fd in range(3, 256):
            try:
                os.fstat(fd)
                top = fd
            except OSError:
                pass
        resource.setrlimit(resource.RLIMIT_NOFILE, (top + 1, top + 1))
    sys.setrecursionlimit(int(limits.get("recursion", 400)) + 20)

    if "audit" in layers:
        sys.addaudithook(_audit)

    def fail(reason, err):
        _state["trusted"] = True
        out = {"status": "error", "reason": reason, "error": err,
               "printed": "".join(_printed["parts"]), "printed_cut": _printed["cut"],
               "cpu_ms": _cpu_ms()}
        if probe:
            out["selftest"] = selftest
        _finish(out)

    code_lines = code.split("\n")
    if "gate" in layers:
        try:
            gate.check_source(code, script_file)
        except gate.GateError as e:
            err = {"kind": "gate", "message": e.reason[:MESSAGE_CAP]}
            if e.line:
                err["line"] = e.line
            fail("forbidden", err)
        except SyntaxError as e:
            err = {"kind": "SyntaxError", "message": (e.msg or "invalid syntax")[:MESSAGE_CAP]}
            if e.lineno:
                err["line"] = e.lineno
            fail("script_error", err)
    try:
        code_obj = compile(code, script_file, "exec", dont_inherit=True)
    except (SyntaxError, ValueError) as e:
        err = {"kind": type(e).__name__, "message": str(getattr(e, "msg", e))[:MESSAGE_CAP]}
        if getattr(e, "lineno", None):
            err["line"] = e.lineno
        fail("script_error", err)

    if "builtins" in layers:
        g = {"__builtins__": _curated_builtins(modules), "__name__": script_file}
    else:
        g = {"__builtins__": _real_builtins, "__name__": script_file}

    _state["allow_exec"] = code_obj
    _state["armed"] = True
    try:
        exec(code_obj, g)
        layout = g.get("layout")
        if not callable(layout):
            _state["trusted"] = True
            fail("script_error", {"kind": "NameError",
                                  "message": "the script defines no function layout(params)"})
        result = layout(params)
        _check_plain(result, "result", 0, [MAX_JSON_NODES])
    except _NotPlain as e:
        fail("bad_result", {"kind": "bad_result", "message": str(e)[:MESSAGE_CAP]})
    except MemoryError:
        fail("memory_limit", {"kind": "MemoryError", "message": "out of memory"})
    except BaseException as e:  # noqa: BLE001 - every failure of Claude's code is reported
        fail("script_error", _script_error(e, code_lines, script_file, plankit_file))
    _state["trusted"] = True
    out = {"status": "ok", "plan": result, "printed": "".join(_printed["parts"]),
           "printed_cut": _printed["cut"], "cpu_ms": _cpu_ms()}
    if probe:
        out["selftest"] = selftest
    _finish(out)


if __name__ == "__main__":
    main()
