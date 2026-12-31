"""Status describes actual desktop routes without granting permission (§11.1)."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess

import pytest

from pulsara_agent.computer_use.features import feature_rows, status_fields
from pulsara_agent.computer_use.schema import COMPUTER_METHODS
from pulsara_agent.identity import random_id

_INSTANCE = random_id("desktop-instance")
_WINDOW = {
    "kind": "DESKTOP_WINDOW",
    "instanceId": _INSTANCE,
    "windowId": random_id("desktop-window"),
}
_APP = {"kind": "DESKTOP_APP", "instanceId": _INSTANCE}
_HELD = {"key": "shift", "target": _WINDOW, "route": "direct", "uncertain": False}
_SAMPLE = random_id("observation")
_CONNECTED = {
    "ok": True,
    "connected": True,
    "platform": "macos",
    "locked": False,
    "control": "agent",
    "accessibility": True,
    "capture": True,
}


def _status(reply=_CONNECTED, **overrides):
    args = {
        "options": {"features": True},
        "target": _WINDOW,
        "confirmed": True,
        "held": [],
        "observation_id": _SAMPLE,
        "has_image": True,
    }
    return status_fields(reply, **(args | overrides))


def _row(rows, method, scope="window", *, branch=None, route=None):
    (result,) = (
        row
        for row in rows
        if (row["method"], row["scope"], row.get("branch"), row.get("route"))
        == (method, scope, branch, route)
    )
    return result


def test_live_feature_combinations_match_the_declaration(tmp_path):
    meta, _, rows = _status()
    assert rows == feature_rows(meta, target=_WINDOW, has_image=True)
    assert {row["method"] for row in rows} == set(COMPUTER_METHODS)
    seen = set()
    for row in rows:
        case = row["method"], row["scope"], row.get("branch"), row.get("route")
        assert case not in seen
        seen.add(case)
        assert set(row["grants"]) <= meta["grants"].keys()
        if row["available"] is not True:
            assert row["reason"]
    # A TS consumer must be able to use every emitted feature without casting.
    root = Path(__file__).resolve().parents[1]
    source = tmp_path / "features.ts"
    source.write_text(
        "const rows: PulsaraComputer.Feature[] = "
        + json.dumps(rows)
        + "\nconst status: PulsaraComputer.Status['meta'] = "
        + json.dumps({"status": "SUCCESS", **meta}),
        encoding="utf-8",
    )
    subprocess.run(
        [
            "node",
            root / "frontend/node_modules/typescript/bin/tsc",
            "--strict",
            "--noEmit",
            "--target",
            "ES2022",
            "--lib",
            "ES2022",
            root / "computer_use/computer.d.ts",
            source,
        ],
        cwd=tmp_path,
        check=True,
    )


def test_status_never_infers_native_facts_or_confirms_a_stale_target():
    meta, _, rows = _status({})
    assert meta["platform"] is None and meta["locked"] is None
    assert not meta["connected"] and meta["control"] == "unknown"
    assert not meta["selectionConfirmed"] and "observationId" not in meta
    assert meta["held"] == []
    assert set(meta["grants"].values()) == {"unavailable"}
    assert _row(rows, "status", "desktop")["available"]
    click = _row(rows, "click", route="direct")
    assert click["supported"] is None and click["available"] is False


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_uninstalled_desktop_driver_preserves_host_platform(platform):
    meta, _, rows = _status({"platform": platform, "connected": False})
    assert meta["platform"] == platform
    assert meta["control"] == "unknown"
    assert not meta["connected"] and meta["locked"] is None
    for row in rows:
        if row["method"] != "status":
            assert row["supported"] is False and row["available"] is False
            assert row["reason"]


def test_keys_and_features_are_independent_and_default_status_is_compact():
    reply = {**_CONNECTED, "keys": ["A", "F3"], "modifiers": ["shift"], "parentPid": 99}
    before = deepcopy(reply)
    meta, _, rows = _status(reply, options={})
    assert rows == [] and "keys" not in meta and "modifiers" not in meta
    assert not {"target", "status", "parentPid", "ok"} & meta.keys()
    meta, _, rows = _status(reply, options={"keys": True})
    assert (
        rows == []
        and meta["keys"] == reply["keys"]
        and meta["modifiers"] == reply["modifiers"]
    )
    meta, _, rows = _status(reply)
    assert rows and "keys" not in meta and reply == before


@pytest.mark.parametrize(
    "state",
    [
        {"control": "user"},
        {"control": "user", "locked": True},
        {"locked": True},
        {"interactive": False},
    ],
)
def test_takeover_or_inactive_desktop_allows_only_status_and_owned_cleanup(state):
    meta, _, rows = _status({**_CONNECTED, **state}, held=[_HELD])
    assert meta["control"] == state.get("control", "agent")
    assert meta["held"] == [_HELD] and not meta["selectionConfirmed"]
    assert _row(rows, "up", "held", branch="key")["available"]
    assert _row(rows, "up", "held", branch="button")["available"] is False
    assert {r["method"] for r in rows if r["available"]} == {
        "status",
        "releaseAll",
        "up",
    }
    assert all(not r["grants"] for r in rows if r["available"])


def test_paused_feature_reasons_match_the_same_status_without_reviving_a_selection():
    meta, message, rows = _status({**_CONNECTED, "control": "user"})
    assert not meta["selectionConfirmed"] and "observationId" not in meta
    assert message
    for row in rows:
        if row["method"] not in {"status", "up", "releaseAll"}:
            assert row["reason"] == message


def test_first_use_requires_only_native_permissions_for_the_requested_feature():
    meta, _, rows = _status({**_CONNECTED, "capture": False})
    assert meta["grants"] == {"accessibility": "granted", "capture": "required"}
    assert _row(rows, "observe", branch="tree")["available"]
    assert not _row(rows, "observe", branch="screenshot")["available"]
    assert not _row(rows, "pixels")["available"]
    for method in ("show", "activate", "perform"):
        assert _row(rows, method)["available"]
    for route in ("direct", "system"):
        for method in ("typeText", "paste", "click"):
            feature = _row(rows, method, route=route)
            assert feature["supported"] and feature["available"]
            assert feature["grants"] == ["accessibility"]

    meta, _, rows = _status({**_CONNECTED, "accessibility": False})
    assert meta["grants"] == {"accessibility": "required", "capture": "granted"}
    for method in ("apps", "launch", "actionSchema", "handoff"):
        assert _row(rows, method, "desktop")["available"]
    for method in ("windows", "select", "perform", "activate", "paste", "click"):
        assert all(row["available"] is False for row in rows if row["method"] == method)


def test_unknown_grant_or_lock_is_not_permission_to_continue():
    meta, _, rows = _status({**_CONNECTED, "accessibility": None, "capture": 1})
    assert meta["grants"] == {"accessibility": "unknown", "capture": "unknown"}
    assert _row(rows, "apps", "desktop")["available"]
    assert _row(rows, "invoke")["available"] is None
    assert _row(rows, "observe", branch="screenshot")["available"] is None
    meta, _, rows = _status({**_CONNECTED, "locked": None})
    assert meta["locked"] is None
    assert _row(rows, "apps", "desktop")["available"] is None


def test_selection_scope_confirmation_and_image_are_separate_evidence():
    meta, _, rows = _status(target=None)
    assert not meta["selectionConfirmed"]
    assert _row(rows, "select", branch="bind")["available"]
    assert _row(rows, "waitFor", "desktop", branch="window")["available"]
    assert not _row(rows, "waitFor", branch="element")["available"]
    assert not _row(rows, "click", route="direct")["available"]
    meta, _, rows = _status(confirmed=False)
    assert not meta["selectionConfirmed"]
    assert _row(rows, "observe", branch="tree")["available"]
    assert not _row(rows, "pressKey", route="direct")["available"]
    meta, _, rows = _status(target=_APP)
    assert _row(rows, "down", "app", branch="key", route="direct")["available"]
    assert not _row(rows, "down", branch="button", route="system")["available"]
    assert not _row(rows, "observe", branch="screenshot")["available"]
    meta, _, rows = _status(has_image=False)
    assert meta["observationId"] == _SAMPLE and not _row(rows, "pixels")["available"]
    _, _, rows = _status(observation_id=None)
    assert _row(rows, "move", branch="relative", route="direct")["available"]
    assert not _row(rows, "pixels")["available"]
    _, _, rows = _status()
    assert _row(rows, "pixels")["available"]


def test_held_inputs_keep_the_original_target_and_route():
    _, _, rows = _status(held=[_HELD])
    assert _row(rows, "click", route="direct")["available"]
    assert not _row(rows, "click", route="system")["available"]
    assert not _row(rows, "launch", "desktop")["available"]
    assert not _row(rows, "select", "app", branch="bind")["available"]
    _, _, rows = _status(held=[{**_HELD, "uncertain": True}])
    assert not _row(rows, "click", route="direct")["available"]
    assert _row(rows, "releaseAll", "desktop")["available"]
