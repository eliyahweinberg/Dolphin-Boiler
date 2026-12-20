#!/usr/bin/env python3
"""PostToolUse hook to run Pyright on edited/written Python files.

Only emits `overwriteResult` when Pyright reports errors, preserving the
original edit/write confirmation style. Outputs `{}` otherwise.
"""

import json
import os
import subprocess
import sys


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("{}")
        return

    tool_call = payload.get("toolCall") or {}
    tool_name = tool_call.get("name", "")
    args = tool_call.get("args") or {}
    file_path = args.get("Path") or args.get("path") or ""

    if not file_path or not file_path.endswith(".py"):
        print("{}")
        return

    cwd = payload.get("cwd") or os.getcwd()
    abs_path = file_path if os.path.isabs(file_path) else os.path.join(cwd, file_path)
    if not os.path.isfile(abs_path):
        print("{}")
        return

    pyright_bin = "/usr/local/bin/pyright"
    if not os.path.isfile(pyright_bin):
        print("{}")
        return

    try:
        proc = subprocess.run(
            [pyright_bin, "--outputjson", abs_path],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=12,
        )
    except Exception:
        print("{}")
        return

    try:
        report = json.loads(proc.stdout)
    except Exception:
        print("{}")
        return

    summary = report.get("summary") or {}
    error_count = summary.get("errorCount", 0)
    if error_count == 0:
        print("{}")
        return

    diagnostics = [
        d for d in (report.get("generalDiagnostics") or []) if d.get("severity") == "error"
    ]
    if not diagnostics:
        print("{}")
        return

    lines = []
    for d in diagnostics:
        start = ((d.get("range") or {}).get("start") or {})
        line = start.get("line", 0) + 1
        col = start.get("character", 0) + 1
        rule = f" ({d['rule']})" if d.get("rule") else ""
        msg = d.get("message", "").strip()
        lines.append(f"{file_path}:{line}:{col}: error: {msg}{rule}")

    if tool_name == "write_file":
        header = f"File written to {file_path}."
    else:
        header = f"Edit applied to {file_path}."

    result = f"{header}\n\nPyright reported {error_count} error(s):\n" + "\n".join(lines)
    print(json.dumps({"overwriteResult": result}))


if __name__ == "__main__":
    main()
