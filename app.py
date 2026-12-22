from __future__ import annotations

import asyncio
import logging
import os
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from acks import IssueStore
from amagi_client import (
    AmagiClient,
    SnapshotFetchError,
    parse_snapshot_urls,
    system_id_from_url,
)
from players import SYSTEM_LABELS, SYSTEM_ORDER, collect_channels
from teams import post_teams, with_card_envelope

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("amagi-dashboard")

LISTEN_PORT = int(os.getenv("LISTEN_PORT", "3003"))
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "300"))
SNAPSHOT_URLS = parse_snapshot_urls(
    os.getenv("SNAPSHOT_URLS") or os.getenv("SNAPSHOT_URL")
)
AMAGI_USERNAME = os.getenv("AMAGI_USERNAME", "")
AMAGI_PASSWORD = os.getenv("AMAGI_PASSWORD", "")
TEAMS_WEBHOOK_URL = os.getenv("TEAMS_WEBHOOK_URL", "").strip()
ACK_FILE = os.getenv("ACK_FILE", "data/acks.json")

templates = Jinja2Templates(directory="templates")
issue_store = IssueStore(ACK_FILE)

_lock = threading.Lock()
_stop = threading.Event()
_client: AmagiClient | None = None
_client_lock = threading.Lock()
_systems: dict[str, dict[str, Any]] = {
    system_id_from_url(url): {
        "id": system_id_from_url(url),
        "ok": False,
        "error": None,
        "data": None,
        "fetched_at": None,
        "source_url": url,
    }
    for url in SNAPSHOT_URLS
}


def _require_credentials() -> None:
    if not AMAGI_USERNAME or not AMAGI_PASSWORD:
        raise RuntimeError(
            "AMAGI_USERNAME and AMAGI_PASSWORD must be set in the environment"
        )


def snapshot_status() -> dict[str, Any]:
    with _lock:
        systems = [dict(item) for item in _systems.values()]
    ok_count = sum(1 for item in systems if item["ok"])
    errors = [item["id"] for item in systems if item["error"]]
    fetched = [item["fetched_at"] for item in systems if item["fetched_at"]]
    return {
        "ok": bool(systems) and all(item["ok"] for item in systems),
        "ok_count": ok_count,
        "system_count": len(systems),
        "errors": errors,
        "fetched_at": max(fetched) if fetched else None,
        "systems": systems,
    }


def _parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def relative_age(generated_at: str | None) -> str:
    parsed = _parse_utc(generated_at)
    if parsed is None:
        return "age unknown"
    seconds = int((datetime.now(timezone.utc) - parsed).total_seconds())
    if seconds < 0:
        seconds = 0
    if seconds < 60:
        return "just now" if seconds < 15 else f"{seconds}s ago"
    minutes = seconds // 60
    if minutes < 60:
        return "1 min ago" if minutes == 1 else f"{minutes} mins ago"
    hours = minutes // 60
    if hours < 48:
        return "1 hour ago" if hours == 1 else f"{hours} hours ago"
    days = hours // 24
    return "1 day ago" if days == 1 else f"{days} days ago"


def _crash_alarms(channels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        alarm
        for channel in channels
        for alarm in channel["alarms"]
        if alarm["kind"] == "crash_risk"
    ]


def _channel_for(
    channels: list[dict[str, Any]], alarm: dict[str, Any]
) -> dict[str, Any] | None:
    for channel in channels:
        if channel["system_id"] == alarm["system_id"] and str(
            channel["feed"]
        ) == str(alarm["feed"]):
            return channel
    return None


def _teams_payload(
    alarm: dict[str, Any],
    channel: dict[str, Any] | None,
    reply_to: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "replyToMessageID": reply_to or "",
        "key": alarm["key"],
        "system": alarm["system_label"],
        "system_id": alarm["system_id"],
        "feed": str(alarm["feed"]),
        "kind": alarm["kind"],
        "side": alarm.get("side"),
        "message": alarm["message"],
        "primary": (channel or {}).get("primary"),
        "secondary": (channel or {}).get("secondary"),
        "verdict": (channel or {}).get("verdict"),
        "test": bool(alarm.get("test")),
    }
    if extra:
        payload.update(extra)
    return with_card_envelope(payload)


def _annotate_alarms(
    alarms: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    issues = issue_store.all()
    new_alarms: list[dict[str, Any]] = []
    tracked_alarms: list[dict[str, Any]] = []
    for alarm in alarms:
        issue = issues.get(alarm["key"]) or {}
        alarm["issue"] = issue
        alarm["message_id"] = issue.get("message_id")
        alarm["mitigations"] = issue.get("mitigations") or []
        if alarm["message_id"]:
            tracked_alarms.append(alarm)
        else:
            new_alarms.append(alarm)
    return new_alarms, tracked_alarms


def sync_teams_alerts() -> None:
    status = snapshot_status()
    channels, _fetch_alarms = collect_channels(status["systems"])
    alarms = _crash_alarms(channels)
    active_keys = {alarm["key"] for alarm in alarms}
    issue_store.prune(active_keys)
    if not TEAMS_WEBHOOK_URL:
        return
    for alarm in alarms:
        issue = issue_store.get(alarm["key"]) or {}
        if issue.get("message_id"):
            continue
        channel = _channel_for(channels, alarm)
        try:
            message_id = post_teams(
                TEAMS_WEBHOOK_URL,
                _teams_payload(alarm, channel, reply_to=""),
            )
            if message_id:
                issue_store.set_posted(alarm["key"], message_id)
                logger.info(
                    "Posted Teams alarm for %s (%s)", alarm["key"], message_id
                )
            else:
                issue_store.set_posted(
                    alarm["key"],
                    "",
                    error="Teams response missing MessageID header",
                )
        except Exception as exc:  # noqa: BLE001 — keep poller alive
            logger.exception("Teams post failed for %s", alarm["key"])
            issue_store.set_posted(alarm["key"], "", error=str(exc))


def dashboard_model() -> dict[str, Any]:
    status = snapshot_status()
    channels, fetch_alarms = collect_channels(status["systems"])
    alarms = _crash_alarms(channels)
    new_alarms, tracked_alarms = _annotate_alarms(alarms)
    alarm_rows: list[dict[str, Any]] = []
    for alarm in new_alarms + tracked_alarms:
        channel = _channel_for(channels, alarm)
        mitigations = alarm.get("mitigations") or []
        alarm_rows.append(
            {
                **alarm,
                "primary": (channel or {}).get("primary"),
                "secondary": (channel or {}).get("secondary"),
                "note_count": len(mitigations),
                "last_mitigation": mitigations[-1] if mitigations else None,
                "posted": bool(alarm.get("message_id")),
            }
        )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for channel in channels:
        grouped.setdefault(channel["system_label"], []).append(channel)
    grouped = {
        label: grouped[label]
        for label in SYSTEM_ORDER
        if label in grouped
    }
    core_meta: dict[str, dict[str, Any]] = {}
    for item in status["systems"]:
        label = SYSTEM_LABELS.get(item["id"], item["id"])
        generated_at = None
        if isinstance(item.get("data"), dict):
            generated_at = item["data"].get("generated_at")
        core_meta[label] = {
            "age": relative_age(generated_at),
            "ok": item.get("ok"),
            "error": item.get("error"),
        }
    return {
        "status": status,
        "channels": channels,
        "grouped": grouped,
        "core_meta": core_meta,
        "new_alarms": new_alarms,
        "tracked_alarms": tracked_alarms,
        "alarm_rows": alarm_rows,
        "poll_interval": POLL_INTERVAL_SECONDS,
        "teams_enabled": bool(TEAMS_WEBHOOK_URL),
    }


def _get_client() -> AmagiClient:
    global _client
    with _client_lock:
        if _client is None:
            _client = AmagiClient(
                username=AMAGI_USERNAME,
                password=AMAGI_PASSWORD,
            )
        return _client


def _store_system(system_id: str, **fields: Any) -> None:
    with _lock:
        _systems[system_id].update(fields)


def fetch_one(url: str) -> None:
    system_id = system_id_from_url(url)
    client = _get_client()
    now = datetime.now(timezone.utc).isoformat()
    try:
        data = client.fetch_snapshot(url)
        _store_system(
            system_id,
            ok=True,
            error=None,
            data=data,
            fetched_at=now,
            source_url=url,
        )
        logger.info("Fetched snapshot for %s", system_id)
    except SnapshotFetchError as exc:
        logger.warning("Snapshot fetch failed for %s: %s", system_id, exc)
        _store_system(system_id, ok=False, error=str(exc), fetched_at=now)
    except Exception as exc:  # noqa: BLE001 — keep poller alive
        logger.exception("Unexpected snapshot fetch error for %s", system_id)
        _store_system(system_id, ok=False, error=str(exc), fetched_at=now)


def fetch_now() -> dict[str, Any]:
    _require_credentials()
    _get_client().reset()
    for url in SNAPSHOT_URLS:
        fetch_one(url)
    try:
        sync_teams_alerts()
    except Exception:
        logger.exception("Teams sync failed")
    return snapshot_status()


def _poller() -> None:
    while not _stop.is_set():
        fetch_now()
        _stop.wait(POLL_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _require_credentials()
    if TEAMS_WEBHOOK_URL:
        logger.info("Teams webhook enabled")
    else:
        logger.info("TEAMS_WEBHOOK_URL is empty; Teams posts are skipped")
    thread = threading.Thread(target=_poller, name="amagi-poller", daemon=True)
    thread.start()
    yield
    _stop.set()


app = FastAPI(title="Amagi snapshot dashboard", lifespan=lifespan)


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    model = dashboard_model()
    model["notice"] = request.query_params.get("notice")
    return templates.TemplateResponse(
        request,
        "index.html",
        model,
    )


@app.post("/refresh")
async def refresh() -> RedirectResponse:
    await asyncio.to_thread(fetch_now)
    return RedirectResponse(url="/", status_code=303)


def _post_mitigation_teams(
    key: str, acked_by: str, note: str, record: dict[str, Any]
) -> None:
    if not TEAMS_WEBHOOK_URL:
        return
    status = snapshot_status()
    channels, _fetch_alarms = collect_channels(status["systems"])
    alarms = _crash_alarms(channels)
    alarm = next((item for item in alarms if item["key"] == key), None)
    if alarm is None:
        alarm = {
            "key": key,
            "system_label": key,
            "system_id": "",
            "feed": "",
            "kind": "crash_risk",
            "side": None,
            "message": note,
        }
    channel = _channel_for(channels, alarm) if alarm.get("system_id") else None
    reply_to = record.get("message_id") or ""
    try:
        message_id = post_teams(
            TEAMS_WEBHOOK_URL,
            _teams_payload(
                alarm,
                channel,
                reply_to=reply_to,
                extra={"acked_by": acked_by, "note": note},
            ),
        )
        if message_id and not reply_to:
            issue_store.set_posted(key, message_id)
        logger.info("Posted Teams mitigation for %s", key)
    except Exception:
        logger.exception("Teams mitigation reply failed for %s", key)


@app.post("/ack")
async def acknowledge(
    key: str = Form(...),
    acked_by: str = Form(...),
    note: str = Form(...),
) -> RedirectResponse:
    record, duplicate = issue_store.add_mitigation(key, acked_by, note)
    if duplicate:
        return RedirectResponse(url="/?notice=duplicate#alarms", status_code=303)
    thread = threading.Thread(
        target=_post_mitigation_teams,
        args=(key, acked_by, note, record),
        daemon=True,
        name="teams-mitigation",
    )
    thread.start()
    return RedirectResponse(url="/?notice=sent#alarms", status_code=303)


@app.get("/api/snapshot")
async def api_snapshot() -> dict[str, Any]:
    return snapshot_status()


@app.get("/api/channels")
async def api_channels() -> dict[str, Any]:
    model = dashboard_model()
    return {
        "fetched_at": model["status"]["fetched_at"],
        "new_alarms": model["new_alarms"],
        "tracked_alarms": model["tracked_alarms"],
        "channels": model["channels"],
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app:app",
        host="0.0.0.0",
        port=LISTEN_PORT,
        reload=False,
    )
