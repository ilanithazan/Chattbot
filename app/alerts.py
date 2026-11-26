"""Operational alerts: always logged, and POSTed to ALERT_WEBHOOK_URL when set.
Alert payloads carry metadata only."""
from __future__ import annotations

import json
import logging
import urllib.request

from app.settings import get_settings

log = logging.getLogger("formaly.alerts")


def alert(event: str, **meta) -> None:
    body = json.dumps({"event": event, **meta}, ensure_ascii=False)
    log.error("ALERT %s", body)
    url = get_settings().alert_webhook_url
    if not url:
        return
    try:
        req = urllib.request.Request(
            url, data=body.encode(), headers={"Content-Type": "application/json"}, method="POST"
        )
        urllib.request.urlopen(req, timeout=3).close()
    except Exception:  # an alerting failure must never break the request
        log.exception("alert webhook failed")
