"""固定の集団実験。個人用 measurements には書き込まない。"""
from datetime import datetime, timedelta, timezone
import hmac
from io import BytesIO
import json
import re
from uuid import UUID, uuid4

from flask import Blueprint, current_app, jsonify, render_template, request, send_file
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from storage import SQLiteStore, StorageError, utc_now

PLAN = [(18, "低中高"), (23, "中高低"), (28, "高低中"),
        (23, "高中低"), (28, "低高中"), (18, "中低高")]
PEOPLE = [f"P{i:03d}" for i in range(1, 11)]
SLOTS = [f"{s}-{r}" for s in range(1, 7) for r in range(1, 4)]
PROTOCOL = "group-v1"


class Conflict(Exception):
    pass


def load(store):
    if isinstance(store, SQLiteStore):
        with store.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS group_runs (
                protocol TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO group_runs VALUES (?,0,'{}')", (PROTOCOL,))
            rev, raw = db.execute("SELECT revision,payload FROM group_runs WHERE protocol=?", (PROTOCOL,)).fetchone()
            return rev, json.loads(raw)
    rows = store.call("GET", {"protocol": "eq." + PROTOCOL}, resource="group_runs")
    if len(rows) != 1:
        raise StorageError()
    return rows[0]["revision"], rows[0]["payload"]


def commit(store, rev, state):
    if isinstance(store, SQLiteStore):
        with store.connect() as db:
            ok = db.execute("""UPDATE group_runs SET revision=revision+1,payload=?
                WHERE protocol=? AND revision=?""", (json.dumps(state), PROTOCOL, rev)).rowcount
    else:
        ok = store.call("PATCH", {"protocol": "eq." + PROTOCOL, "revision": f"eq.{rev}"},
                        {"revision": rev + 1, "payload": state}, resource="group_runs")
    if not ok:
        raise Conflict("更新が競合しました。再読み込みして確認してください。")


def complete(v):
    return isinstance(v, list) and len(v) == 3 and None not in v


def summary(state, slots):
    values = [v for k in slots for v in state.get(k, {}).get("scores", {}).values()]
    return dict(env=sum("event_id" in state.get(k, {}) for k in slots),
                done=sum(map(complete, values)), absent=values.count("欠席"),
                missing=len(slots)*10-sum(map(complete, values))-values.count("欠席"))


def jst(time):
    return datetime.fromisoformat(time).astimezone(timezone(timedelta(hours=9))).strftime("%Y/%m/%d %H:%M:%S")


def export(state, demo, rev):
    book = Workbook()
    env = book.active
    env.title = "環境測定"
    ratings = book.create_sheet("個人評価")
    label = "検証環境・テストデータ" if demo else "集団実験"
    base = ["区分", "版", "実験回", "ラウンド", "設定温度（℃）", "明るさ", "ラウンドID", "測定ID"]
    env.append(base + ["端末", "受信日時（日本時間）", "実測温度（℃）", "湿度（%RH）", "ADC生値"])
    ratings.append(base + ["被験者", "状態", "快適性 C", "温冷感 T", "明るさ感 L"])
    for k in SLOTS:
        s, r = map(int, k.split("-"))
        temp, lights = PLAN[s-1]
        item = state.get(k, {})
        common = [label, rev, s, r, temp, lights[r-1], item.get("round_id"), item.get("event_id")]
        if "event_id" in item:
            env.append(common + [item["device_id"], jst(item["received_at"]), item["temperature"],
                                 item["humidity"], item["light"]])
        for pid in PEOPLE:
            v = item.get("scores", {}).get(pid)
            status = "完了" if complete(v) else "欠席" if v == "欠席" else "一部欠測" if v else "未入力"
            ratings.append(common + [pid, status] + (v if isinstance(v, list) else [None]*3))
    for sheet in book:
        sheet.freeze_panes = "E2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="12596D")
            sheet.column_dimensions[cell.column_letter].width = 40 if cell.column in (7, 8) else 28 if cell.column in (1, 10) else 18
    out = BytesIO()
    book.save(out)
    out.seek(0)
    return send_file(out, as_attachment=True, download_name="group-test.xlsx" if demo else "group.xlsx")


def group_routes(store, protected, number):
    bp = Blueprint("group", __name__, url_prefix="/group")

    @bp.before_request
    def isolate_demo():
        if current_app.config["DEMO_MODE"] and not isinstance(store, SQLiteStore):
            return jsonify(message="検証には専用のローカル DB を使用してください。"), 403

    @bp.errorhandler(Conflict)
    def conflict(error):
        return jsonify(message=str(error)), 409

    @bp.errorhandler(ValueError)
    def bad(_):
        return jsonify(message="入力値または測定形式が正しくありません。"), 400

    def body():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValueError()
        return data

    @bp.get("")
    @protected
    def page():
        rev, state = load(store)
        tab = request.args.get("view", "manage")
        if tab not in ("manage", "entry", "progress"):
            raise ValueError()
        s = number(request.args.get("s", 1), "s", 1, 6, True)
        return render_template("group.html", plan=PLAN, people=PEOPLE, s=s, tab=tab,
                               demo=current_app.config["DEMO_MODE"], rev=rev, state=state,
                               total=summary(state, SLOTS), jst=jst,
                               device=state[SLOTS[len(state)-1]]["device_id"] if state else "uno-r4-01",
                               counts=[summary(state, SLOTS[i:i+3]) for i in range(0,18,3)])

    @bp.post("/arm")
    @protected
    def arm():
        d = body()
        rev, state = load(store)
        k = d.get("slot")
        device = d.get("device_id")
        if k not in SLOTS or not isinstance(device, str) or not re.fullmatch("[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", device):
            raise ValueError()
        if rev != d.get("revision") or "event_id" in state.get(k, {}):
            raise Conflict("画面を更新し、測定済みの条件を確認してください。")
        if any("event_id" not in v for v in state.values()):
            raise Conflict("受付中の測定を完了するか、取り消してください。")
        if any("event_id" not in state.get(x, {}) for x in SLOTS[:SLOTS.index(k)]):
            raise Conflict("実験順序を確認してください。")
        state[k] = dict(round_id=str(uuid4()), device_id=device)
        commit(store, rev, state)
        return jsonify(state[k])

    @bp.post("/cancel")
    @protected
    def cancel():
        d = body()
        rev, state = load(store)
        k = d.get("slot")
        if k not in SLOTS or k not in state or "event_id" in state[k] or d.get("round_id") != state[k]["round_id"]:
            raise Conflict("受付状態が変わりました。")
        del state[k]
        commit(store, rev, state)
        return jsonify(ok=True)

    @bp.post("/data")
    def receive():
        key = current_app.config["INGEST_API_KEY"]
        if not key or not hmac.compare_digest(request.headers.get("X-API-Key", "").encode(), key.encode()):
            return jsonify(message="認証エラー"), 401
        d = body()
        if set(d) != {"schema_version","round_id","device_id","event_id","temperature","humidity","light"} or d["schema_version"] != 2:
            raise ValueError()
        for field in ("event_id", "round_id"):
            if str(UUID(str(d[field]))) != d[field]:
                raise ValueError()
        for field, lo, hi in [("temperature",-40,80), ("humidity",0,100), ("light",0,1023)]:
            d[field] = number(d[field], field, lo, hi, field == "light")
        rev, state = load(store)
        for slot, item in state.items():
            if item.get("event_id") == d["event_id"]:
                if all(item.get(k) == v for k,v in d.items()):
                    return jsonify(slot=slot, duplicate=True)
                raise Conflict("測定IDが重複しています。")
        for slot, item in state.items():
            if item["round_id"] == d["round_id"] and item["device_id"] == d["device_id"] and "event_id" not in item:
                item.update(d, received_at=utc_now(), scores={})
                try:
                    commit(store, rev, state)
                except Conflict:
                    return jsonify(message="同じ測定IDで再送してください。"), 503
                return jsonify(slot=slot, duplicate=False)
        raise Conflict("受付中のラウンドと端末を確認してください。")

    @bp.post("/scores")
    @protected
    def scores():
        d = body()
        rev, state = load(store)
        rows = d.get("rows")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 30:
            raise ValueError()
        if rev != d.get("revision"):
            raise Conflict("更新があります。再読み込みして転記内容を確認してください。")
        seen = set()
        for row in rows:
            if not isinstance(row, list) or len(row) != 4:
                raise ValueError()
            k, event, pid, v = row
            if k not in SLOTS or pid not in PEOPLE:
                raise ValueError()
            item = state.get(k, {})
            if not event or item.get("event_id") != event or (k,pid) in seen:
                raise Conflict("重複入力または測定IDの不一致です。")
            seen.add((k,pid))
            if v != "欠席" and (not isinstance(v,list) or len(v)!=3 or
                              any(x is not None and (type(x) is not int or not 1<=x<=5) for x in v)):
                raise ValueError()
            if v == [None]*3:
                item["scores"].pop(pid, None)
            else:
                item["scores"][pid] = v
        commit(store, rev, state)
        return jsonify(ok=True)

    @bp.get("/export.xlsx")
    @protected
    def download():
        rev, state = load(store)
        return export(state, current_app.config["DEMO_MODE"], rev)

    return bp
