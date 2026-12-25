#!/usr/bin/env python3
import csv
import hashlib
import io
import json
import math
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


CONFIG_DIR = Path(
    os.environ.get("NEW_API_CONFIG_DIR", "~/.config/newapi-dashboard")
).expanduser()
EXPORT_URL_FILE = Path(
    os.environ.get("NEW_API_EXPORT_URL_FILE", str(CONFIG_DIR / "export_url"))
).expanduser()
USER_ID_FILE = Path(
    os.environ.get("NEW_API_USER_ID_FILE", str(CONFIG_DIR / "user_id"))
).expanduser()
TOKEN_FILE = Path(
    os.environ.get("NEW_API_TOKEN_FILE", str(CONFIG_DIR / "access_token"))
).expanduser()
DATA_DIR = Path(
    os.environ.get("NEW_API_DATA_DIR", "/var/www/newapi-dashboard/data")
).expanduser()
MONTHS_DIR = DATA_DIR / "months"
STATE_DIR = Path(
    os.environ.get("NEW_API_STATE_DIR", "~/newapi-dashboard-runtime/state")
).expanduser()
TIME_ZONE = timezone(timedelta(hours=8))
REQUIRED_FIELDS = {"时间", "类型", "令牌名称", "模型名称", "花费", "请求ID"}


def read_setting(environment_name, file_path):
    value = os.environ.get(environment_name, "").strip()
    if value:
        return value
    try:
        value = file_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise RuntimeError(
            f"Missing {environment_name}; set it or create {file_path}"
        )
    if not value:
        raise RuntimeError(f"Configuration file is empty: {file_path}")
    return value


def quota_settings():
    def setting(name, default):
        key = "NEW_API_" + name.upper()
        path = CONFIG_DIR / name
        return read_setting(key, path) if os.environ.get(key) or path.exists() else default

    switch = setting("quota_enabled", "false").lower()
    if switch in ("0", "false", "off", "no"):
        return {"enabled": False}
    if switch not in ("1", "true", "on", "yes"):
        raise ValueError("Invalid NEW_API_QUOTA_ENABLED")
    baseline = float(setting("quota_baseline", "150"))
    if not math.isfinite(baseline) or baseline <= 0:
        raise ValueError("NEW_API_QUOTA_BASELINE must be a positive CNY amount")
    return {"enabled": True, "baseline": baseline}


def sync_quotas(config, export_url, user_id, token):
    if not config["enabled"]:
        return
    try:
        from quota_collector import update_quotas
        count = update_quotas(export_url, user_id, token, DATA_DIR)
        print("Updated period quotas for {} API keys".format(count))
        config["failed"] = False
    except Exception as error:
        # Never log a response body or credentials.
        print("Quota sync failed ({}). Keeping previous snapshot.".format(
            type(error).__name__), file=sys.stderr)
        config["failed"] = True


def add_months(value, offset):
    month_index = value.year * 12 + value.month - 1 + offset
    return datetime(month_index // 12, month_index % 12 + 1, 1, tzinfo=TIME_ZONE)


def download_month(month_start, export_url, user_id, token):
    month_end = add_months(month_start, 1)
    query = urllib.parse.urlencode({
        "type": 0,
        "start_timestamp": int(month_start.timestamp()),
        "end_timestamp": int(month_end.timestamp()) - 1,
    })
    request = urllib.request.Request(
        f"{export_url}?{query}",
        headers={
            "New-Api-User": user_id,
            "Authorization": f"Bearer {token}",
            "User-Agent": "newapi-dashboard/1.0",
        },
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        payload = response.read()

    text = payload.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    fields = set(reader.fieldnames or [])
    missing = REQUIRED_FIELDS - fields
    if missing:
        raise RuntimeError(f"Invalid CSV, missing fields: {', '.join(sorted(missing))}")

    return payload, sum(1 for _ in reader)


def publish_month(month_start, payload):
    month_id = month_start.strftime("%Y-%m")
    year_dir = MONTHS_DIR / month_start.strftime("%Y")
    year_dir.mkdir(parents=True, exist_ok=True)
    target = year_dir / f"{month_id}.csv"
    temporary = target.with_suffix(".csv.tmp")
    temporary.write_bytes(payload)
    os.chmod(temporary, 0o644)
    os.replace(temporary, target)
    return target


def update_month(month_start, export_url, user_id, token):
    payload, row_count = download_month(month_start, export_url, user_id, token)
    target = publish_month(month_start, payload)
    print(f"Published {month_start:%Y-%m}: {row_count} rows -> {target}")


def mark_finalized(month_start):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    marker = STATE_DIR / f"{month_start:%Y-%m}.finalized"
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(datetime.now(TIME_ZONE).isoformat(), encoding="utf-8")
    os.replace(temporary, marker)
    return marker


def summarize_month(payload, month_id):
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")), strict=True)
    fields = ("花费", "提示词tokens", "补全tokens", "请求耗时ms")
    if (set(fields) | {"时间", "类型", "令牌名称", "模型名称"}) - set(reader.fieldnames or []):
        raise ValueError("Missing summary columns: " + month_id)
    groups = {}
    count = 0
    totals = [0] * 5
    for row in reader:
        count += 1
        if row["类型"].strip().lower() != "consume":
            continue
        stamp = row["时间"].strip().replace("T", " ", 1)
        day = stamp[:10]
        if len(day) != 10 or not day.startswith(month_id + "-"):
            raise ValueError("Invalid summary date in " + month_id)
        datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        key = (day, row["令牌名称"].strip(), row["模型名称"].strip())
        values = groups.setdefault(key, [0] * 5)
        values[0] += 1
        totals[0] += 1
        for i, field in enumerate(fields, 1):
            try:
                number = Decimal(row[field].replace(",", "").strip() or "0")
            except InvalidOperation:
                continue  # Same zero fallback as numberValue in index.html.
            if number.is_finite():
                values[i] += number
                totals[i] += number
    if [sum(v[i] for v in groups.values()) for i in range(5)] != totals:
        raise ValueError("Summary totals mismatch: " + month_id)
    # day, raw member, model, requests, cost, prompt, completion, latency sum
    return count, totals[0], [list(key) + values for key, values in groups.items()]


def publish_summary(path, previous):
    payload = path.read_bytes()
    version = hashlib.sha256(payload).hexdigest()
    target = DATA_DIR / "summary" / path.parent.name / (path.stem + ".json")
    relative = target.relative_to(DATA_DIR).as_posix()
    if (previous.get("dataVersion") == version and previous.get("summary") == relative
            and previous.get("summaryVersion") == 1 and target.is_file()
            and hashlib.sha256(target.read_bytes()).hexdigest() == previous.get("summaryHash")):
        return {k: previous[k] for k in ("rows", "consumeRows", "summary", "dataVersion",
                                         "summaryVersion", "summaryHash")}
    try:
        count, requests, rows = summarize_month(payload, path.stem)
    except ValueError as error:
        # Other New API exports may use timestamps that only the CSV reader understands.
        # Leave this month on the legacy path instead of blocking the entire archive.
        reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")), strict=True)
        if REQUIRED_FIELDS - set(reader.fieldnames or []):
            raise
        print("{}: using CSV fallback ({})".format(path.stem, error), file=sys.stderr)
        return {"rows": sum(1 for _ in reader), "dataVersion": version}
    document = {"version": 1, "id": path.stem, "dataVersion": version, "rows": rows}
    encoded = json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
                         default=float).encode("utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".json.tmp")
    temporary.write_bytes(encoded)
    os.chmod(temporary, 0o644)
    os.replace(temporary, target)
    print("{}: {} requests -> {} groups, {} bytes".format(path.stem, requests, len(rows), len(encoded)))
    return {"rows": count, "consumeRows": requests, "summary": relative, "dataVersion": version,
            "summaryVersion": 1, "summaryHash": hashlib.sha256(encoded).hexdigest()}


def rebuild_manifest(current_month, quotas, preserve_timestamp=False):
    index = DATA_DIR / "index.json"
    old = json.loads(index.read_text(encoding="utf-8-sig")) if index.exists() else {}
    previous = {m["id"]: m for m in old.get("months", [])}
    months = []
    for path in sorted(MONTHS_DIR.glob("*/????-??.csv")):
        month_id = path.stem
        months.append({
            "id": month_id,
            "year": int(month_id[:4]),
            "month": int(month_id[5:7]),
            "file": f"months/{month_id[:4]}/{month_id}.csv",
            **publish_summary(path, previous.get(month_id, {})),
            "complete": month_id < current_month.strftime("%Y-%m"),
        })

    if preserve_timestamp and quotas["enabled"]:
        quotas["failed"] = old.get("quotas", {}).get("failed", False)
    manifest = {
        "quotas": quotas,
        "version": 1,
        "updatedAt": datetime.now(TIME_ZONE).isoformat(),
        "months": months,
    }
    if preserve_timestamp and old.get("updatedAt"):
        manifest["updatedAt"] = old["updatedAt"]
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = DATA_DIR / "index.json.tmp"
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(temporary, 0o644)
    os.replace(temporary, DATA_DIR / "index.json")
    if not quotas["enabled"] and old.get("quotas", {}).get("enabled"):
        try:
            (DATA_DIR / "quotas.json").unlink()
        except FileNotFoundError:
            pass


def main():
    quotas = quota_settings()
    if sys.argv[1:] == ["--rebuild-summary"]:
        if not any(MONTHS_DIR.glob("*/????-??.csv")):
            raise RuntimeError("No local CSV archives")
        rebuild_manifest(datetime.now(TIME_ZONE), quotas, preserve_timestamp=True)
        return
    supported_arguments = {"--refresh-previous"}
    unknown_arguments = set(sys.argv[1:]) - supported_arguments
    if unknown_arguments:
        raise RuntimeError(f"Unknown arguments: {', '.join(sorted(unknown_arguments))}")

    export_url = read_setting("NEW_API_EXPORT_URL", EXPORT_URL_FILE)
    user_id = read_setting("NEW_API_USER_ID", USER_ID_FILE)
    token = read_setting("NEW_API_ACCESS_TOKEN", TOKEN_FILE)

    now = datetime.now(TIME_ZONE)
    current_month = datetime(now.year, now.month, 1, tzinfo=TIME_ZONE)
    previous_month = add_months(current_month, -1)

    update_month(current_month, export_url, user_id, token)

    previous_marker = STATE_DIR / f"{previous_month:%Y-%m}.finalized"
    if "--refresh-previous" in sys.argv[1:] or not previous_marker.exists():
        update_month(previous_month, export_url, user_id, token)
        marker = mark_finalized(previous_month)
        print(f"Finalized {previous_month:%Y-%m}: {marker}")
    else:
        print(f"Skipped finalized month: {previous_month:%Y-%m}")

    sync_quotas(quotas, export_url, user_id, token)
    rebuild_manifest(current_month, quotas)
    print(f"Dashboard updated at {datetime.now(TIME_ZONE).isoformat()}")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Update failed: {error}", file=sys.stderr)
        raise
