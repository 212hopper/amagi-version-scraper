from __future__ import annotations

import logging
from typing import Any

import requests

logger = logging.getLogger(__name__)


def _fact(title: str, value: Any) -> dict[str, str]:
    text = "" if value is None else str(value)
    return {"title": title, "value": text or "—"}


def adaptive_card(payload: dict[str, Any]) -> dict[str, Any]:
    is_reply = bool(payload.get("replyToMessageID"))
    if is_reply:
        body: list[dict[str, Any]] = [
            {
                "type": "TextBlock",
                "size": "Medium",
                "weight": "Bolder",
                "text": "Mitigation",
                "wrap": True,
            },
            {
                "type": "TextBlock",
                "text": payload.get("note") or "",
                "wrap": True,
            },
            {
                "type": "TextBlock",
                "isSubtle": True,
                "text": f"By {payload.get('acked_by') or 'unknown'}",
                "wrap": True,
            },
        ]
        return {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.4",
            "body": body,
        }

    primary = payload.get("primary") or {}
    secondary = payload.get("secondary") or {}
    is_test = bool(payload.get("test"))
    title = "TEST — incorrect instance type" if is_test else "Incorrect instance type"
    facts = [
        _fact("System", payload.get("system")),
        _fact("Channel", payload.get("feed")),
        _fact("Side", payload.get("side")),
        _fact("Primary instance", primary.get("node_type")),
        _fact("Primary video", primary.get("video_mode")),
        _fact("Secondary instance", secondary.get("node_type")),
        _fact("Secondary video", secondary.get("video_mode")),
        _fact("Verdict", payload.get("verdict")),
    ]
    body = [
        {
            "type": "TextBlock",
            "size": "Large",
            "weight": "Bolder",
            "color": "Attention",
            "text": title,
            "wrap": True,
        },
        {
            "type": "TextBlock",
            "text": payload.get("message") or "",
            "wrap": True,
        },
        {"type": "FactSet", "facts": facts},
    ]
    return {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": body,
    }


def with_card_envelope(payload: dict[str, Any]) -> dict[str, Any]:
    card = adaptive_card(payload)
    payload["type"] = "message"
    payload["attachments"] = [
        {
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": card,
        }
    ]
    return payload


def message_id_from_headers(headers: Any) -> str | None:
    if not headers:
        return None
    for name in ("MessageID", "MessageId", "messageid", "message-id"):
        value = headers.get(name)
        if value:
            return str(value).strip()
    return None


def post_teams(webhook_url: str, payload: dict[str, Any]) -> str | None:
    response = requests.post(webhook_url, json=payload, timeout=30)
    response.raise_for_status()
    message_id = message_id_from_headers(response.headers)
    if not message_id:
        logger.warning("Teams webhook returned no MessageID header")
    return message_id
