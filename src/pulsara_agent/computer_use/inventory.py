"""Private native records and the session-local public objects they identify."""

from __future__ import annotations

from dataclasses import dataclass, field

from pulsara_agent.identity import random_id, require_id

from .results import Problem


def _key(record):
    # Only trusted, complete platform identity records are compared. Their
    # external IDs, paths and process start facts never become Pulsara IDs.
    if isinstance(record, dict):
        return tuple(sorted((key, _key(value)) for key, value in record.items()))
    if isinstance(record, list):
        return tuple(map(_key, record))
    return record


@dataclass(slots=True)
class _Identities:
    kind: str
    _by_key: dict = field(default_factory=dict)
    _records: dict[str, dict] = field(default_factory=dict)

    def bind(self, record: dict, *, parent: str | None = None) -> str:
        key = parent, _key(record)
        if key not in self._by_key:
            value = random_id(self.kind)
            self._by_key[key] = value
            self._records[value] = record
        return self._by_key[key]

    def resolve(self, value: str) -> dict:
        try:
            return self._records[require_id(value, self.kind)]
        except (KeyError, ValueError) as exc:
            raise Problem(
                "目标不属于当前桌面会话或已失效。请重新用 apps() 或 windows() 查找。"
            ) from exc


class Inventory:
    """Never use PID, foreground, title or list position to join two reads."""

    def __init__(self):
        self.apps = _Identities("desktop-app")
        self.instances = _Identities("desktop-instance")
        self.windows = _Identities("desktop-window")
        self.owners: dict[str, str] = {}
        self.window_info: dict[str, dict] = {}

    def app(self, row: dict) -> dict:
        native = row["app"]
        if any(instance["app"] != native for instance in row["instances"]):
            raise ValueError("Instance does not belong to the reported application")
        return {
            "appId": self.apps.bind(native),
            "name": native["name"],
            "platformId": native.get("platformId"),
            "path": native.get("path"),
            "instances": [
                {
                    "target": {
                        "kind": "DESKTOP_APP",
                        "instanceId": self.instances.bind(instance),
                    },
                    "pid": instance.get("pid"),
                }
                for instance in row["instances"]
            ],
        }

    def window_id(self, instance_id: str, ref: dict | None) -> str | None:
        if ref is None:
            return None
        require_id(ref["observationId"], "observation")
        if type(ref["index"]) is not int or ref["index"] < 1:
            raise ValueError("Invalid native window reference")
        value = self.windows.bind(ref, parent=instance_id)
        self.owners[value] = instance_id
        return value

    def window(self, instance_id: str, row: dict) -> dict:
        value = self.window_id(instance_id, row["ref"])
        if value is None:
            raise ValueError("Missing native window reference")
        info = {
            "target": self.window_target(value),
            "parentId": self.window_id(instance_id, row.get("parent")),
            "title": row["title"],
            **{
                k: row.get(k)
                for k in (
                    "bounds",
                    "unit",
                    "visible",
                    "minimized",
                    "onCurrentDesktop",
                    "foreground",
                    "modal",
                )
            },
        }
        self.window_info[value] = info
        return info

    def window_target(self, window_id: str) -> dict:
        self.windows.resolve(window_id)
        return {
            "kind": "DESKTOP_WINDOW",
            "instanceId": self.owners[window_id],
            "windowId": window_id,
        }

    def targeted(self, target: dict) -> dict:
        result = {
            "instance": self.instances.resolve(target["instanceId"]),
            "target": target,
        }
        if "windowId" in target:
            if self.window_target(target["windowId"]) != target:
                raise Problem(
                    "windowId 与 instanceId 不属于同一目标。请重新查询 windows()。"
                )
            result["window"] = self.windows.resolve(target["windowId"])
        return result
