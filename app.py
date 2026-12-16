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

from analysis.analyze import analyze
from research_plan import research_routes
from storage import SQLiteStore, SupabaseStore, StorageError, EventConflict, SessionConflict

FIELDS = ("event_id", "received_at", "device_id", "schema_version", "temperature",
          "humidity", "light", "comfort", "thermal", "brightness", "session_id", "claimed_session_id",
          "association_reason", "participant_code", "condition_name")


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
    if "session_id" in data:
        if not modern:
            raise ValueError("session_id requires three ratings")
        row["claimed_session_id"] = str(UUID(str(data["session_id"])))
    row["device_id"] = device
    row["received_at"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    return row


def excel_value(cell, value):
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"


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
        scopes = ("all", "assigned", "unassigned", "formal")
        scope = request.args.get("scope", scopes[0])
        if scope not in scopes:
            raise ValueError("scope")
        result["scope"] = scope
        if request.args.get("session_id"):
            if scope == "unassigned":
                raise ValueError("session_id")
            result["session_id"] = str(UUID(request.args["session_id"]))
        if "session_id" in result and "scope" not in request.args:
            result["scope"] = "assigned"
        return result

    @app.errorhandler(SessionConflict)
    def session_conflict(_error):
        return jsonify(message="実験・枠・端末の状態が変わりました。進捗を更新して確認してください。"), 409

    @app.errorhandler(StorageError)
    def storage_unavailable(_error):
        return jsonify(message="保存先に接続できません。時間をおいて再試行してください。"), 503

    def object_body():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValueError()
        return body

    @app.get("/api/experiments")
    @protected
    def experiment_list():
        return jsonify(**store.experiments(), server_time=datetime.now(timezone.utc).isoformat())

    @app.post("/api/experiments")
    @protected
    def experiment_create():
        try:
            body = object_body()
            name = body.get("name")
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120 or any(ord(c) < 32 for c in name):
                raise ValueError()
            target = number(body.get("target"), "target", 1, 10000, True)
        except (ValueError, OverflowError):
            return jsonify(message="実験名と目標件数（1～10,000）を確認してください。"), 400
        row = dict(id=str(uuid4()), name=name.strip(), target=target)
        store.create_experiment(row)
        return jsonify(row), 201

    @app.post("/api/sessions")
    @protected
    def session_start():
        try:
            body = object_body()
            experiment_id = str(UUID(str(body.get("experiment_id"))))
            device_id = body.get("device_id")
            if not isinstance(device_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", device_id):
                raise ValueError()
            participant_code = body.get("participant_code")
            condition = body.get("condition_name")
            if not isinstance(participant_code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", participant_code):
                raise ValueError()
            if not isinstance(condition, str) or not 1 <= len(condition.strip()) <= 120 or any(ord(c) < 32 for c in condition):
                raise ValueError()
            adaptation = number(body.get("adaptation_seconds"), "adaptation_seconds", 0, 3600, True)
        except (ValueError, OverflowError):
            return jsonify(message="実験、端末、被試者コード、条件、適応時間を確認してください。"), 400
        row = dict(id=str(uuid4()), experiment_id=experiment_id, device_id=device_id,
                   participant_code=participant_code, condition_name=condition.strip(), adaptation_seconds=adaptation)
        store.start_session(row)
        return jsonify(row), 201

    @app.post("/api/sessions/<uuid:session_id>/end")
    @protected
    def session_end(session_id):
        try:
            cancel = object_body().get("cancel", False)
            if not isinstance(cancel, bool):
                raise ValueError()
        except ValueError:
            return jsonify(message="終了方法を確認してください。"), 400
        if not store.end_session(str(session_id), cancel):
            return jsonify(message="実施中のセッションが見つかりません。"), 404
        return jsonify(status="ok")

    @app.get("/api/analysis")
    @protected
    def analysis():
        try:
            selected = filters()
            if "scope" not in request.args and "session_id" not in selected:
                selected["scope"] = "formal"
            rows = store.query(selected, 10001, 0)
        except ValueError:
            return jsonify(message="検索条件を確認してください。"), 400
        if len(rows) > 10000:
            return jsonify(message="1万件を超えています。検索条件を絞り込んでください。"), 413
        return jsonify(analyze(rows))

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
        for index, row in enumerate(rows, start=2):
            for column, field in enumerate(FIELDS, start=1):
                excel_value(sheet.cell(row=index, column=column), row.get(field))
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
                     "session_id: 実験セッション ID。空欄は未割当。送信されたセッション ID と端末、受付状態を照合します。",
                     "未割当・取消済み・旧方式の推定割当は要確認。正式集計には割当済みを選択。",
                     "旧データの thermal / brightness は欠測。0 や 3 で補完しない。"]:
            notes.append([line])
        notes.column_dimensions["A"].width = 110
        output = BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, as_attachment=True, download_name="environment_data.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    from group_mode import group_routes
    app.register_blueprint(group_routes(store, protected, number))
    app.register_blueprint(research_routes(store, protected))
    return app


# 既存の Render 起動コマンド gunicorn app:app を維持する。
app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
