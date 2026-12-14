"""Runs the Producer's workbench code for one shot (prototype, agents/workbench.py).

`python -m agents.workbench_child <folder>`: Django is set up, the environment's keys are taken
out of the environment (the app's settings still hold them: a build for main must not), the
names the code set last time are loaded from the folder, one JSON line {"code": ...} is read
from stdin, the code runs with cwd = the folder, and one line "@@ANSWER@@" + JSON {out, shown,
error, redraws} is written. Names that can be pickled are kept for the next call."""

import contextlib
import io
import json
import os
import pickle
import sys
import traceback
import types

FOLDER = sys.argv[1]
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "adforge.settings")
    import django

    django.setup()
for name in list(os.environ):
    if any(word in name for word in ("KEY", "SECRET", "TOKEN", "PASSWORD", "DSN")):
        del os.environ[name]
os.chdir(FOLDER)

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import PIL  # noqa: E402
import PIL.Image  # noqa: E402

from agents import workbench_bench as bench  # noqa: E402

KEPT = "_names.pkl"
# The code's own imports and functions, run again before each later call (they can't be pickled).
DEFS = "_defs.py"


def definitions(code: str) -> str:
    import ast

    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ""
    kinds = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef)
    return "\n".join(
        ast.get_source_segment(code, node) or "" for node in tree.body if isinstance(node, kinds)
    )


def main() -> None:
    request = json.loads(sys.stdin.readline())
    names: dict[str, object] = {"bench": bench, "np": np, "cv2": cv2, "PIL": PIL}
    if os.path.exists(KEPT):
        try:
            with open(KEPT, "rb") as kept:
                names.update(pickle.load(kept))
        except Exception:
            pass
    if os.path.exists(DEFS):
        for chunk in open(DEFS).read().split("\n#--\n"):
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    exec(compile(chunk, "<your earlier code>", "exec"), names)
            except BaseException:
                pass
    found = definitions(request["code"])
    if found:
        with open(DEFS, "a") as kept:
            kept.write(found + "\n#--\n")
    buffer = io.StringIO()
    error = None
    try:
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            exec(compile(request["code"], "<your code>", "exec"), names)
    except BaseException:
        error = traceback.format_exc(limit=4)
    keep = {}
    for name, value in names.items():
        if name.startswith("__") or name in ("bench", "np", "cv2", "PIL"):
            continue
        if isinstance(value, (types.ModuleType, types.FunctionType, type)):
            continue
        try:
            pickle.dumps(value)
        except Exception:
            continue
        keep[name] = value
    with open(KEPT, "wb") as kept:
        pickle.dump(keep, kept)
    out = "\n".join(
        line
        for line in buffer.getvalue().splitlines()
        if not line.startswith(("Pictures are drawn", "Once OpenAI", "Calls to gpt"))
    )
    sys.__stdout__.write(
        "@@ANSWER@@"
        + json.dumps(
            {
                "out": out[-6000:],
                "shown": list(bench.shown)[:4],
                "error": error,
                "redraws": bench.redraws["n"],
            }
        )
        + "\n"
    )
    sys.__stdout__.flush()


main()
