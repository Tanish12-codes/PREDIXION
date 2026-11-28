"""Guard: no credentials in tracked files (INC-2411: DB password and vendor key
were committed in infra/main.tf and .env; VAPT and the DPO both flagged it).

Runs over `git ls-files`, so it checks exactly what would be pushed.
"""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PATTERNS = {
    "URL with embedded password": re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@"),
    "hard-coded password": re.compile(r"""(?i)\bpassword\s*[:=]\s*["'][^"'\s]{4,}["']"""),
    # e.g. vbz_live_...: short vendor prefix, token containing a digit
    "vendor live key": re.compile(r"\b[a-z]{2,6}_live_(?=[A-Za-z0-9_]*\d)[A-Za-z0-9_]{8,}"),
    "AWS access key id": re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"),
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}


def _tracked_files():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [ROOT / p for p in out.splitlines() if p]


def test_no_credentials_in_tracked_files():
    hits = []
    for path in _tracked_files():
        if path.name == "test_no_secrets.py" or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for name, rx in PATTERNS.items():
            for m in rx.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                hits.append(f"{path.relative_to(ROOT)}:{line}: {name}")
    assert not hits, "credentials committed:\n" + "\n".join(hits)


def test_env_file_is_ignored():
    r = subprocess.run(["git", "check-ignore", ".env"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, ".env must be git-ignored; use .env.example"
