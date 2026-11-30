import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any


def save_staging_json(storage_path: str, prefix: str, item_id: str, data: Any) -> str:
    staging_dir = Path(storage_path) / "staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", item_id)
    target = staging_dir / f"{prefix}_{safe_id}.json"

    payload = json.dumps(data, ensure_ascii=False)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{target.stem}_", suffix=".tmp", dir=str(staging_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp_path, target)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise

    return str(target)


def load_staging_json(staging_path: str) -> Any:
    path = Path(staging_path)
    if not path.exists():
        raise FileNotFoundError(f"Staging payload file not found: {staging_path}")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def cleanup_staging_file(staging_path: str) -> None:
    if not staging_path:
        return
    path = Path(staging_path)
    if path.exists():
        path.unlink()
