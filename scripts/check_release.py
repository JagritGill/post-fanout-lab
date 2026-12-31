"""Check the exact staged/tracked release inventory and obvious secret patterns."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {".github/workflows/verify.yml", ".gitignore", "AGENTS.md", "LICENSE",
            "README.md", "RESEARCH.md", "composer.html", "post_fanout.py",
            "examples/launch.json", "scripts/check_release.py",
            "tests/test_post_fanout.py", "tests/composer.test.cjs"}
patterns = [
    rb"gh[pousr]_[A-Za-z0-9]{30,}",
    rb"AKIA[0-9A-Z]{16}",
    rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    rb"(?i)bearer [a-z0-9_-]{35,}",
]
files = set(subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().strip("\x00").split("\x00"))
if files != EXPECTED:
    raise SystemExit(f"Unexpected release inventory: extra={sorted(files-EXPECTED)}, missing={sorted(EXPECTED-files)}")
for name in sorted(files):
    path = ROOT / name
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f"Unexpected file type: {name}")
    data = path.read_bytes()
    if any(re.search(pattern, data) for pattern in patterns):
        raise SystemExit(f"Review possible secret in {name}")
    if b"/Users/" in data and path.name != "check_release.py":
        raise SystemExit(f"Review local path in {name}")
print(f"Release inventory and pattern scan passed ({len(files)} files); manual provenance review still required.")
