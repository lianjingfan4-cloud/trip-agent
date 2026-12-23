"""Public interface to a browser's long-term travel preferences."""

import re
from dataclasses import dataclass
from hashlib import sha256

from .profile import FIELDS, extract, for_role, retrieve, valid
from .store import Conflict, MemoryStore, Unavailable

__all__ = ["Conflict", "MemoryManager", "Unavailable"]


@dataclass(frozen=True)
class Recall:
    version: str
    hints: dict
    candidates: dict

    def context(self, role):
        return for_role(self.hints, role)

    def preview(self):
        return {"version": self.version, "items": for_role(self.candidates, "planner")}


class MemoryManager:
    def __init__(self, path, token):
        if not isinstance(token, str) or not re.fullmatch("[a-f0-9]{32}", token):
            raise ValueError("请从原浏览器打开旅行记忆")
        self.owner = sha256(token.encode("ascii")).hexdigest()
        self.store = MemoryStore(path)

    def profile(self):
        return self.store.read(self.owner)

    def recall(self, trip, instruction=""):
        profile = self.profile()
        items = profile["items"]
        candidates = {
            key: value
            for key, value in extract(instruction or trip["custom_requirements"]).items()
            if value != items.get(key, {}).get("value")
        }
        return Recall(profile["version"], retrieve(items, trip, instruction), candidates)

    def commit_generation(self, recall):
        return self.store.change(self.owner, recall.version, "generate", recall.candidates)

    def manage(self, operation, data):
        version = data.get("version")
        if operation == "profile":
            result = self.profile()
        elif operation == "update":
            key = data.get("key")
            value = data.get("value")
            if (
                not isinstance(key, str)
                or key not in FIELDS
                or "value" not in data
                or (value is not None and not valid(key, value))
            ):
                raise ValueError("请选择有效的旅行偏好")
            result = self.store.change(self.owner, version, "manual", {key: value})
        elif operation in ("clear", "undo"):
            result = self.store.change(self.owner, version, operation)
        elif operation in ("confirm", "learn"):
            # Always re-extract from the user's words. Never ingest a model summary,
            # arbitrary key/value pairs, previously accepted turns or a full itinerary.
            changes = extract(data.get("text"))
            if not changes:
                raise ValueError("没有识别出长期偏好，请换一种说法或手动选择")
            result = self.store.change(
                self.owner, version, "revision" if operation == "confirm" else "manual", changes
            )
        else:
            raise ValueError("不支持的记忆操作")
        return dict(
            result,
            fields={
                key: {"label": label, "options": options} for key, (label, options, _) in FIELDS.items()
            },
        )
