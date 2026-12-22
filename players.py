from __future__ import annotations

import os
import re
from typing import Any

SYSTEM_LABELS = {
    "dazn-blu4x": "Blue",
    "dazn-grn4x": "Green",
    "dazn-red4x": "Red",
    "dazn-yel4x": "Yellow",
    "dazn-liprd": "Linear",
}
SYSTEM_ORDER = ["Blue", "Green", "Red", "Yellow", "Linear"]
IGNORED_FEEDS = {
    ("dazn-liprd", "tst50"),
    ("dazn-liprd", "tst59"),
}

SAFE_INSTANCE_TYPES = {"c6i.8xlarge", "c8i.8xlarge"}
CRASH_POOLS = {"playout-a", "playout-b"}
_PROGRESSIVE_RE = re.compile(r"p[\d.]+$", re.IGNORECASE)


def demo_fake_alarm_enabled() -> bool:
    return os.getenv("DEMO_FAKE_ALARM", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def is_progressive(video_mode: str | None) -> bool:
    if not video_mode:
        return False
    return bool(_PROGRESSIVE_RE.search(str(video_mode).strip()))


def system_label(system_id: str) -> str:
    return SYSTEM_LABELS.get(system_id, system_id)


def natural_feed_key(feed: str) -> tuple:
    parts = re.split(r"(\d+)", str(feed).strip().lower())
    key: list[tuple] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((1, int(part)))
        else:
            key.append((0, part))
    return tuple(key)


def _player_side(player: dict[str, Any]) -> str:
    role = str(player.get("role") or "").lower()
    if role in {"primary", "secondary"}:
        return role
    pool = str(player.get("pool") or "").lower()
    if pool.endswith("-a") or pool == "playout-a":
        return "primary"
    if pool.endswith("-b") or pool == "playout-b":
        return "secondary"
    return role or "unknown"


def _summarize_player(player: dict[str, Any] | None) -> dict[str, Any] | None:
    if not player:
        return None
    return {
        "pod": player.get("pod"),
        "pool": player.get("pool"),
        "role": player.get("role"),
        "node_type": player.get("node_type"),
        "video_mode": player.get("video_mode"),
        "status": player.get("status"),
        "ready": player.get("ready"),
        "risk": player.get("risk"),
        "fallback": player.get("fallback"),
        "zone": player.get("zone"),
    }


def _alarm(
    system_id: str,
    feed: str,
    kind: str,
    message: str,
    side: str | None = None,
) -> dict[str, Any]:
    key = f"{system_id}:{feed}:{kind}"
    if side:
        key = f"{key}:{side}"
    return {
        "key": key,
        "system_id": system_id,
        "system_label": system_label(system_id),
        "feed": feed,
        "kind": kind,
        "side": side,
        "message": message,
    }


def _player_alarms(
    system_id: str, feed: str, side: str, player: dict[str, Any]
) -> list[dict[str, Any]]:
    alarms: list[dict[str, Any]] = []
    status = player.get("status")
    if status and str(status).lower() != "running":
        alarms.append(
            _alarm(
                system_id,
                feed,
                "not_running",
                f"{side} player status is {status}",
                side,
            )
        )
    if player.get("ready") is False:
        alarms.append(
            _alarm(
                system_id,
                feed,
                "not_ready",
                f"{side} player is not ready",
                side,
            )
        )
    node_type = player.get("node_type")
    video_mode = player.get("video_mode")
    pool = player.get("pool")
    if (
        is_progressive(video_mode)
        and pool in CRASH_POOLS
        and node_type not in SAFE_INSTANCE_TYPES
    ):
        alarms.append(
            _alarm(
                system_id,
                feed,
                "crash_risk",
                (
                    f"{side} player on {node_type} in {pool} with progressive "
                    f"{video_mode} (allowed: {', '.join(sorted(SAFE_INSTANCE_TYPES))})"
                ),
                side,
            )
        )
    return alarms


def _synthetic_test_channel(system_id: str) -> dict[str, Any]:
    primary = {
        "pod": "player-test-primary",
        "pool": "playout-a",
        "role": "primary",
        "node_type": "c7i.8xlarge",
        "video_mode": "1920x1080p59.94",
        "status": "Running",
        "ready": True,
        "risk": True,
        "fallback": False,
        "zone": "eu-central-1a",
    }
    secondary = {
        "pod": "player-test-secondary",
        "pool": "playout-b",
        "role": "secondary",
        "node_type": "c6i.8xlarge",
        "video_mode": "1920x1080p59.94",
        "status": "Running",
        "ready": True,
        "risk": False,
        "fallback": False,
        "zone": "eu-central-1b",
    }
    alarm = _alarm(
        system_id,
        "TEST",
        "crash_risk",
        (
            "TEST ALARM — primary player on c7i.8xlarge in playout-a with "
            "progressive 1920x1080p59.94 (allowed: "
            f"{', '.join(sorted(SAFE_INSTANCE_TYPES))})"
        ),
        "primary",
    )
    alarm["test"] = True
    return {
        "system_id": system_id,
        "system_label": system_label(system_id),
        "feed": "TEST",
        "video_mode": "1920x1080p59.94",
        "verdict": "ILLEGAL INSTANCE",
        "primary": _summarize_player(primary),
        "secondary": _summarize_player(secondary),
        "extra_players": [],
        "alarms": [alarm],
        "has_alarm": True,
    }


def extract_channels(system_id: str, data: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    feeds = ((data.get("playout") or {}).get("feeds")) or []
    channels: list[dict[str, Any]] = []
    for feed in feeds:
        if not isinstance(feed, dict):
            continue
        feed_id = str(feed.get("feed") or "")
        if (system_id, feed_id) in IGNORED_FEEDS:
            continue
        players = [p for p in (feed.get("players") or []) if isinstance(p, dict)]
        primary = next((p for p in players if _player_side(p) == "primary"), None)
        secondary = next((p for p in players if _player_side(p) == "secondary"), None)
        if primary is not None:
            primary = dict(primary)
        if secondary is not None:
            secondary = dict(secondary)
        demo_primary = False
        if (
            demo_fake_alarm_enabled()
            and system_id == "dazn-blu4x"
            and feed_id in {"16", "CH16", "22"}
            and primary is not None
        ):
            primary["node_type"] = "c7i.8xlarge"
            demo_primary = True
        leftover = [
            p
            for p in players
            if p is not primary and p is not secondary
        ]
        alarms: list[dict[str, Any]] = []
        if primary is None:
            alarms.append(
                _alarm(
                    system_id,
                    feed_id,
                    "missing_primary",
                    "Primary player is not online",
                    "primary",
                )
            )
        else:
            alarms.extend(_player_alarms(system_id, feed_id, "primary", primary))
            if demo_primary:
                for alarm in alarms:
                    if alarm["kind"] == "crash_risk" and alarm.get("side") == "primary":
                        alarm["test"] = True
                        alarm["message"] = "TEST ALARM — " + alarm["message"]
        if secondary is None:
            alarms.append(
                _alarm(
                    system_id,
                    feed_id,
                    "missing_secondary",
                    "Secondary player is not online",
                    "secondary",
                )
            )
        else:
            alarms.extend(_player_alarms(system_id, feed_id, "secondary", secondary))
        snapshot_verdict = feed.get("verdict")
        verdict = snapshot_verdict
        if any(a["kind"] == "crash_risk" for a in alarms):
            verdict = "ILLEGAL INSTANCE"
        elif snapshot_verdict and str(snapshot_verdict).upper() not in {"OK", "OKAY"}:
            if not any(a["kind"].startswith("missing_") for a in alarms):
                alarms.append(
                    _alarm(
                        system_id,
                        feed_id,
                        "feed_verdict",
                        f"Feed verdict is {verdict}",
                    )
                )
        channels.append(
            {
                "system_id": system_id,
                "system_label": system_label(system_id),
                "feed": feed_id,
                "video_mode": feed.get("video_mode"),
                "verdict": verdict,
                "primary": _summarize_player(primary),
                "secondary": _summarize_player(secondary),
                "extra_players": leftover,
                "alarms": alarms,
                "has_alarm": bool(alarms),
            }
        )
    if demo_fake_alarm_enabled() and system_id == "dazn-blu4x":
        channels.append(_synthetic_test_channel(system_id))
    channels.sort(
        key=lambda item: (
            SYSTEM_ORDER.index(item["system_label"])
            if item["system_label"] in SYSTEM_ORDER
            else 99,
            natural_feed_key(str(item["feed"])),
        )
    )
    return channels


def collect_channels(systems: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    channels: list[dict[str, Any]] = []
    fetch_alarms: list[dict[str, Any]] = []
    for item in systems:
        system_id = item["id"]
        if item.get("error"):
            fetch_alarms.append(
                _alarm(
                    system_id,
                    "*",
                    "fetch_failed",
                    item["error"],
                )
            )
        channels.extend(extract_channels(system_id, item.get("data")))
    return channels, fetch_alarms
