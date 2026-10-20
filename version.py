import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path

VERSION = "v1.0"   # 手动修改这里
BJ_TZ = timezone(timedelta(hours=8))

def get_git_version() -> dict:
    cwd = Path(__file__).resolve().parent
    try:
        ts = subprocess.check_output(
            ["git", "log", "-1", "--format=%ct"],
            cwd=cwd, stderr=subprocess.DEVNULL, timeout=3,
        ).decode().strip()
        commit_time = datetime.fromtimestamp(int(ts), BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        commit_time = "unknown"
    return {"version": VERSION, "commit_time": commit_time}

