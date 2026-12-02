"""Check tracked paths and Git history for private data or local runtime files."""
from pathlib import PurePosixPath
import subprocess


DEMO_FILES = {
    "artifacts/demo/visits.csv",
    "artifacts/ml/demo/churn_30d.cbm",
    "artifacts/ml/demo/churn_90d.cbm",
    "artifacts/ml/demo/churn_180d.cbm",
    "artifacts/ml/demo/spend_90d.cbm",
    "artifacts/ml/demo/metrics.json",
    "artifacts/ml/validation-demo/benchmark.json",
    "artifacts/ml/validation-demo/metrics.json",
}


def git(*args):
    return subprocess.check_output(["git", *args], text=True, encoding="utf-8")


def forbidden(name: str) -> bool:
    path = PurePosixPath(name)
    if not name.strip() or name in DEMO_FILES:
        return False
    return (
        bool({"data", "cards", "artifacts", "logs", "pgdata", ".local", ".venv", "node_modules"} & set(path.parts))
        or path.suffix.lower() in {".xls", ".xlsx", ".rar", ".zip", ".dump", ".cbm", ".pass", ".sqlite3", ".log"}
        or (path.name.startswith(".env") and path.name != ".env.example")
    )


if __name__ == "__main__":
    tracked = git("ls-files", "-z").split("\0")
    history = git("-c", "core.quotepath=false", "log", "--all", "--format=", "--name-only").splitlines()
    counts = [len({name for name in names if forbidden(name)}) for names in (tracked, history)]
    print(f"Private/local paths in index: {counts[0]}; in available history: {counts[1]}")
    raise SystemExit(bool(any(counts)))
