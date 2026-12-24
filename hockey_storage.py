"""One data directory for the scanner and the Flask dashboard."""

import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path


def data_file(name):
    # Bothost mounts /app/data across Git builds. Keep local runs in the cwd.
    folder = Path(
        os.environ.get("DATA_DIR")
        or ("/app/data" if Path.cwd() == Path("/app") else ".")
    )
    folder.mkdir(parents=True, exist_ok=True)
    return str(folder / name)


def import_existing():
    """Copy surviving legacy files only on first run. Never replace a volume file."""
    for name in ("stats.json", "state.json", "predictions.json", "hockey_lab.sqlite3"):
        if name.endswith(".sqlite3") and os.getenv("HOCKEY_LAB_DB"):
            continue
        dest = Path(data_file(name))
        src = Path(name)
        if dest.exists() or dest.resolve() == src.resolve() or not src.is_file():
            continue
        fd, tmp = tempfile.mkstemp(dir=dest.parent)
        os.close(fd)
        try:
            if name.endswith(".sqlite3"):
                from contextlib import closing

                with (
                    closing(sqlite3.connect(str(src))) as old,
                    closing(sqlite3.connect(tmp)) as new,
                ):
                    old.backup(new)
            else:
                shutil.copyfile(src, tmp)
                payload = json.loads(Path(tmp).read_text(encoding="utf-8"))
                if not isinstance(payload, list if name == "stats.json" else dict):
                    raise ValueError("Неверная структура файла")
            if not dest.exists():
                os.replace(tmp, dest)
                print(f"Скопирован {name} в каталог данных", flush=True)
        except (OSError, ValueError, sqlite3.Error) as exc:
            print(f"Не удалось скопировать {name}: {exc}", flush=True)
        finally:
            Path(tmp).unlink(missing_ok=True)


def save_atomic(path, data):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
