"""Read current API-key period quotas without publishing credentials."""
import json
import math
import os
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

TIME_ZONE = timezone(timedelta(hours=8))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get_json(base_url, path, user_id, token):
    request = urllib.request.Request(base_url + path, headers={
        "Authorization": "Bearer " + token,
        "New-Api-User": user_id,
        "User-Agent": "newapi-dashboard/1.0",
    })
    with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
        payload = json.load(response)
    if payload.get("success") is not True:
        raise ValueError("Quota API returned an unsuccessful response")
    return payload["data"]


def number(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("Invalid quota field: " + field)
    return value


def collect_quotas(export_url, user_id, token):
    parts = urllib.parse.urlsplit(export_url)
    prefix, separator, _ = parts.path.rpartition("/api/")
    if parts.scheme not in ("https", "http") or not parts.hostname or not separator:
        raise ValueError("Quota collection requires an /api/ export URL")
    base_url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, prefix, "", ""))
    status = get_json(base_url, "/api/status", user_id, token)
    unit = number(status.get("quota_per_unit"), "quota_per_unit")
    rate = number(status.get("usd_exchange_rate"), "usd_exchange_rate")
    if unit <= 0 or rate <= 0 or status.get("quota_display_type") != "CNY":
        raise ValueError("Unsupported quota currency configuration")
    items, seen, page, expected = [], set(), 1, None
    while True:
        query = urllib.parse.urlencode({"p": page, "size": 100})
        data = get_json(base_url, "/api/token/?" + query, user_id, token)
        total = number(data.get("total"), "total")
        if not isinstance(total, int):
            raise ValueError("Invalid quota total")
        if expected is None:
            expected = total
        if total != expected or not isinstance(data.get("items"), list):
            raise ValueError("Quota pagination changed during collection")
        rows = data["items"]
        if not rows and len(items) < total:
            raise ValueError("Incomplete quota pagination")
        for row in rows:
            identity = number(row.get("id"), "id")
            if identity in seen:
                raise ValueError("Duplicate quota id")
            seen.add(identity)
            if not isinstance(row.get("name"), str):
                raise ValueError("Invalid quota name")
            item = {"id": identity, "name": row["name"],
                    "periodType": row.get("period_type", ""),
                    "periodDays": number(row.get("period_days", 0), "period_days"),
                    "unit": row.get("period_limit_unit", "")}
            if item["periodType"] not in ("", "days", "week", "month") or item["unit"] not in ("", "cny", "quota"):
                raise ValueError("Unsupported quota period or unit")
            for target, field in (("limit", "period_quota_limit"), ("used", "period_used_quota"),
                                  ("remaining", "period_remaining_quota"), ("resetAt", "period_reset_at")):
                item[target] = number(row.get(field), field)
            items.append(item)
        if len(items) >= total:
            if len(items) != total:
                raise ValueError("Unexpected quota count")
            break
        page += 1
        if page > 1000:
            raise ValueError("Quota pagination exceeded limit")
    return {"version": 1, "updatedAt": datetime.now(TIME_ZONE).isoformat(),
            "currency": {"symbol": "¥", "quotaPerUnit": unit, "displayRate": rate}, "items": items}


def update_quotas(export_url, user_id, token, data_dir):
    snapshot = collect_quotas(export_url, user_id, token)
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=str(data_dir),
                                         prefix=".quotas-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(snapshot, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(str(temporary), 0o644)
        os.replace(str(temporary), str(data_dir / "quotas.json"))
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return len(snapshot["items"])
