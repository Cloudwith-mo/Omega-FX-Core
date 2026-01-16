from __future__ import annotations

import subprocess
import sys


TASKS = {
    "lint": ["python", "-m", "compileall", "omega", "scripts", "tests"],
    "test": ["python", "-m", "unittest", "tests.smoke_core"],
    "run-dry": ["python", "-m", "omega", "start", "--config", "config/core.yaml", "--dry-run"],
    "doctor": ["python", "-m", "omega", "doctor", "--config", "config/core.yaml"],
}


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python tasks.py <task> [extra args]")
        print("Tasks:", ", ".join(sorted(TASKS.keys())))
        return 2

    task = sys.argv[1]
    if task not in TASKS:
        print(f"Unknown task: {task}")
        print("Tasks:", ", ".join(sorted(TASKS.keys())))
        return 2

    cmd = list(TASKS[task])
    extra = sys.argv[2:]
    if extra:
        if extra[0] == "--":
            extra = extra[1:]
        cmd.extend(extra)

    result = subprocess.run(cmd)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
