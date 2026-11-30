"""室内環境データ API。旧 /data ペイロードとの互換性を維持する。"""
from datetime import datetime, timezone
from functools import wraps
from io import BytesIO
import hmac
import math
import os
import re
from uuid import UUID, uuid4

from flask import Flask, jsonify, request, send_file, render_template
from openpyxl import Workbook

from storage import SQLiteStore, SupabaseStore, StorageError, EventConflict

FIELDS = ("event_id", "received_at", "device_id", "schema_version", "temperature",
          "humidity", "light", "comfort", "thermal", "brightness")


def number(value, name, low, high, integer=False):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(name)
    result = float(value)
    if not math.isfinite(result) or not low <= result <= high:
        raise ValueError(name)
    if integer and result != int(result):
        raise ValueError(name)
    return int(result) if integer else result


def validate(data):
    if not isinstance(data, dict):
        raise ValueError("JSON object required")
    version = number(data.get("schema_version", 1), "schema_version", 1, 2, True)
    modern = version == 2 or any(k in data for k in ("comfort", "thermal", "brightness"))
    row = {
        "temperature": number(data.get("temperature"), "temperature", -40, 80),
        "humidity": number(data.get("humidity"), "humidity", 0, 100),
        "light": number(data.get("light"), "light", 0, 1023, True),
        "schema_version": 2 if modern else 1,
    }
    if modern:
        for name in ("comfort", "thermal", "brightness"):
            row[name] = number(data.get(name), name, 1, 5, True)
        if "sensory" in data and number(data["sensory"], "sensory", 1, 5, True) != row["comfort"]:
            raise ValueError("sensory and comfort differ")
        row["event_id"] = str(UUID(str(data.get("event_id"))))
    else:
        row.update(comfort=number(data.get("sensory"), "sensory", 1, 5, True),
                   thermal=None, brightness=None, event_id=str(uuid4()))
    device = data.get("device_id", "uno-r4")
    if not isinstance(device, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", device):
        raise ValueError("device_id")
    row["device_id"] = device
    row["received_at"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    return row


def timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timezone required")
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def create_app(config=None, store=None):
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=4096,
                      STORAGE_BACKEND=os.getenv("STORAGE_BACKEND", "sqlite"),
                      SQLITE_PATH=os.getenv("SQLITE_PATH", "measurements.db"),
                      INGEST_API_KEY=os.getenv("INGEST_API_KEY", ""),
                      DASHBOARD_PASSWORD=os.getenv("DASHBOARD_PASSWORD", ""),
                      DEMO_MODE=False,
                      ALLOW_LEGACY_INGEST=os.getenv("ALLOW_LEGACY_INGEST", "false").lower() == "true")
    if config:
        app.config.update(config)
    if os.getenv("RENDER") == "true":
        if app.config["STORAGE_BACKEND"] != "supabase":
            raise RuntimeError("Render requires STORAGE_BACKEND=supabase")
        if not app.config["DASHBOARD_PASSWORD"]:
            raise RuntimeError("Render requires DASHBOARD_PASSWORD")
        if not app.config["INGEST_API_KEY"] and not app.config["ALLOW_LEGACY_INGEST"]:
            raise RuntimeError("Render requires INGEST_API_KEY or explicit legacy migration setting")
    if store is None:
        backend = app.config["STORAGE_BACKEND"]
        if backend == "sqlite":
            store = SQLiteStore(app.config["SQLITE_PATH"])
        elif backend == "supabase":
            store = SupabaseStore(os.environ.get("SUPABASE_URL", ""), os.environ.get("SUPABASE_KEY", ""))
        else:
            raise RuntimeError("Unknown STORAGE_BACKEND")
    app.extensions["measurement_store"] = store

    def protected(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            password = app.config["DASHBOARD_PASSWORD"]
            auth = request.authorization
            if password and (not auth or auth.username != "research" or not hmac.compare_digest((auth.password or "").encode(), password.encode())):
                return jsonify(status="error", message="Authentication required"), 401, {"WWW-Authenticate": 'Basic realm="Research"'}
            return fn(*args, **kwargs)
        return wrapped

    def filters():
        result = {}
        for field in ("start", "end"):
            if request.args.get(field):
                result[field] = timestamp(request.args[field])
        if "start" in result and "end" in result and result["start"] > result["end"]:
            raise ValueError("start after end")
        if request.args.get("device_id"):
            device = request.args["device_id"]
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", device):
                raise ValueError("device_id")
            result["device_id"] = device
        return result

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        return response

    @app.get("/")
    def home():
        return "Arduino Cloud Server is Running!"

    @app.get("/healthz")
    def health():
        # 生存確認のみ。データベースの疎通確認を表すものではない。
        return jsonify(status="ok", backend=app.config["STORAGE_BACKEND"])

    @app.post("/data")
    def receive_data():
        if request.content_length is not None and request.content_length > app.config["MAX_CONTENT_LENGTH"]:
            return jsonify(status="error", message="Payload too large"), 413
        key = app.config["INGEST_API_KEY"]
        if key and not hmac.compare_digest(request.headers.get("X-API-Key", "").encode(), key.encode()):
            return jsonify(status="error", message="Unauthorized"), 401
        try:
            row = validate(request.get_json(silent=True))
            duplicate = store.save(row)
        except (ValueError, TypeError, OverflowError):
            return jsonify(status="error", message="Invalid measurement payload"), 400
        except EventConflict:
            return jsonify(status="error", message="event_id already has different data"), 409
        except StorageError:
            app.logger.error("Measurement storage unavailable")
            return jsonify(status="error", message="Storage unavailable; retry with same event_id"), 503
        app.logger.info("Measurement accepted event_id=%s duplicate=%s", row["event_id"], duplicate)
        return jsonify(status="success", message="Data received", event_id=row["event_id"], duplicate=duplicate), 200

    @app.get("/dashboard")
    @protected
    def dashboard():
        return render_template("dashboard.html", backend=app.config["STORAGE_BACKEND"], demo=app.config["DEMO_MODE"])

    @app.get("/api/readings")
    @protected
    def readings():
        try:
            limit = number(request.args.get("limit", "100"), "limit", 1, 500, True)
            offset = number(request.args.get("offset", "0"), "offset", 0, 1000000, True)
            rows = store.query(filters(), limit + 1, offset)
        except (ValueError, OverflowError):
            return jsonify(status="error", message="Invalid query; use ISO 8601 times with timezone"), 400
        except StorageError:
            return jsonify(status="error", message="Storage unavailable"), 503
        return jsonify(rows=rows[:limit], has_more=len(rows) > limit, limit=limit, offset=offset)

    @app.get("/export.xlsx")
    @protected
    def export():
        try:
            rows = store.query(filters(), 10001, 0)
        except ValueError:
            return jsonify(status="error", message="Invalid query"), 400
        except StorageError:
            return jsonify(status="error", message="Storage unavailable"), 503
        if len(rows) > 10000:
            return jsonify(status="error", message="More than 10000 rows; narrow the date range"), 413
        wb = Workbook()
        sheet = wb.active
        sheet.title = "環境データ"
        sheet.append(list(FIELDS))
        for row in rows:
            sheet.append([row.get(field) for field in FIELDS])
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width = 24
        notes = wb.create_sheet("定義")
        for line in ["received_at: サーバー受信時刻（UTC）。センサー測定時刻ではない。",
                     "light: GL5549 の ADC 生値（10 bit、0～1023）。lux ではない。配線によって増減方向が変わる。",
                     "comfort: 1 非常に不快、2 やや不快、3 普通、4 やや快適、5 非常に快適",
                     "thermal: 1 寒い、2 やや寒い、3 どちらでもない、4 やや暑い、5 暑い",
                     "brightness: 1 暗い、2 やや暗い、3 どちらでもない、4 やや明るい、5 明るい",
                     "旧データの thermal / brightness は欠測。0 や 3 で補完しない。"]:
            notes.append([line])
        notes.column_dimensions["A"].width = 110
        output = BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, as_attachment=True, download_name="environment_data.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    return app


# 既存の Render 起動コマンド gunicorn app:app を維持する。
app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
