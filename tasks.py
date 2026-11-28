"""Developer tasks, cross-platform (the Makefile delegates here).

    python tasks.py test       # unit + regression tests
    python tasks.py sim        # one simulated calling day (~40 s)
    python tasks.py compare    # before/after tables from results/*.json
    python tasks.py lint       # byte-compile everything, frozen files unchanged, ruff if installed

Standard library only. Exits non-zero if any step fails.
"""
import shutil
import subprocess
import sys

PY = sys.executable
BASELINE = "d14300a"  # untouched 24-Nov import; the frozen files must match it
FROZEN = ["pacer/telephony.py", "sim/report.py"]


def _lint_steps():
    steps = [
        [PY, "-m", "compileall", "-q", "pacer", "sim", "tests", "tasks.py"],
        ["git", "diff", "--exit-code", BASELINE, "--", *FROZEN],
    ]
    if shutil.which("ruff"):
        steps.append(["ruff", "check", "pacer", "sim", "tests", "tasks.py"])
    else:
        print("lint: ruff not installed, skipping style checks (pip install ruff to enable)")
    return steps


TASKS = {
    "test": lambda: [[PY, "-m", "pytest", "-q"]],
    "sim": lambda: [[PY, "-m", "sim.run_campaign", *sys.argv[2:]]],
    "compare": lambda: [[PY, "-m", "sim.compare"]],
    "lint": _lint_steps,
}


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in TASKS:
        print(__doc__)
        return 2
    for cmd in TASKS[sys.argv[1]]():
        print("$", " ".join(cmd), flush=True)
        rc = subprocess.call(cmd)
        if rc != 0:
            return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
