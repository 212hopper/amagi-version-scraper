from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_lock = threading.Lock()


class IssueStore:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def all(self) -> dict[str, Any]:
        with _lock:
            return self._load()

    def get(self, key: str) -> dict[str, Any] | None:
        return self.all().get(key)

    def _blank(self, key: str) -> dict[str, Any]:
        return {
            "key": key,
            "message_id": None,
            "posted_at": None,
            "post_error": None,
            "mitigations": [],
        }

    def set_posted(
        self, key: str, message_id: str, error: str | None = None
    ) -> dict[str, Any]:
        with _lock:
            data = self._load()
            record = data.get(key) or self._blank(key)
            record["message_id"] = message_id or None
            record["post_error"] = error
            if message_id:
                record["posted_at"] = datetime.now(timezone.utc).isoformat()
            data[key] = record
            self._save(data)
        return record

    def add_mitigation(
        self, key: str, acked_by: str, note: str, dedupe_seconds: int = 90
    ) -> tuple[dict[str, Any], bool]:
        entry = {
            "acked_by": acked_by.strip() or "unknown",
            "note": note.strip(),
            "acked_at": datetime.now(timezone.utc).isoformat(),
        }
        with _lock:
            data = self._load()
            record = data.get(key) or self._blank(key)
            mitigations = record.setdefault("mitigations", [])
            if mitigations:
                last = mitigations[-1]
                if (
                    last.get("acked_by") == entry["acked_by"]
                    and last.get("note") == entry["note"]
                    and _within_seconds(last.get("acked_at"), dedupe_seconds)
                ):
                    return record, True
            mitigations.append(entry)
            data[key] = record
            self._save(data)
        return record, False

    def prune(self, active_keys: set[str]) -> None:
        with _lock:
            data = self._load()
            kept = {key: value for key, value in data.items() if key in active_keys}
            if kept != data:
                self._save(kept)


def _within_seconds(acked_at: str | None, window: int) -> bool:
    if not acked_at:
        return False
    text = str(acked_at).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()
    return 0 <= age <= window
