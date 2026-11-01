import base64
import hashlib
import json
import os
import re
import threading
import time
from email import message_from_string
from pathlib import Path

from core.blocks import is_block_page
from core.config import get_config


CACHE_FILE = re.compile(r"^[0-9a-f]{64}\.json\Z")
CACHE_FOLDER = re.compile(r"^[0-9a-f]{2}\Z")
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _settings() -> dict:
    return get_config()["cache"]


def cache_root() -> Path:
    root = Path(_settings()["dir"]).expanduser()
    return root if root.is_absolute() else PROJECT_ROOT / root


def _path(url: str, headers: dict | None) -> Path:
    material = url + "\n" + json.dumps(headers or {}, sort_keys=True)
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return cache_root() / digest[:2] / f"{digest}.json"


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def load(url: str, headers: dict | None = None) -> dict | None:
    settings = _settings()
    if not settings["enabled"]:
        return None
    try:
        payload = json.loads(_path(url, headers).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if time.time() - payload.get("stored_at", 0) > settings["ttl"]:
        return None
    try:
        return {
            "ok": True,
            "status": payload["status"],
            "final_url": payload["final_url"],
            "headers": message_from_string(payload["headers"]),
            "data": base64.b64decode(payload["data"]),
            "truncated": False,
            "error": None,
            "cached": True,
        }
    except (KeyError, TypeError, ValueError):
        return None


def clear() -> int:
    root = cache_root()
    removed = 0
    if not root.is_dir():
        return removed
    folders = [f for f in root.glob("??") if f.is_dir() and CACHE_FOLDER.match(f.name)]
    for folder in folders:
        for entry in folder.glob("*.json"):
            if not CACHE_FILE.match(entry.name) or not entry.name.startswith(folder.name):
                continue
            try:
                entry.unlink()
                removed += 1
            except OSError:
                continue
    for folder in folders:
        try:
            folder.rmdir()
        except OSError:
            continue
    try:
        root.rmdir()
    except OSError:
        pass
    return removed


def store(url: str, headers: dict | None, result: dict) -> None:
    if not _settings()["enabled"]:
        return
    if not result["ok"] or result["status"] != 200 or result["truncated"]:
        return
    data = result["data"]
    if is_block_page(data[:20_000].decode("utf-8", errors="ignore")):
        return
    header_text = "".join(f"{key}: {value}\n" for key, value in result["headers"].items())
    payload = {
        "stored_at": time.time(),
        "status": result["status"],
        "final_url": result["final_url"],
        "headers": header_text,
        "data": base64.b64encode(data).decode("ascii"),
    }
    path = _path(url, headers)
    temp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        _private_dir(path.parent.parent)
        _private_dir(path.parent)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload))
        os.replace(temp, path)
    except OSError:
        try:
            temp.unlink()
        except OSError:
            pass
