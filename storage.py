"""SQLite と Supabase REST の共通保存層。クラウド障害時の暗黙のローカル退避はしない。"""
from datetime import datetime, timedelta, timezone
import json
import logging
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen
import research_local


class StorageError(Exception):
    pass


class SessionConflict(Exception):
    pass


class EventConflict(Exception):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def same_event(existing, incoming):
    return existing.get("claimed_session_id") == incoming.get("claimed_session_id") and all(
        existing.get(k) == v for k, v in incoming.items() if k != "received_at")


class SQLiteStore:
    def __init__(self, path):
        self.path = str(path)
        if self.path == ":memory:":
            raise ValueError("Use a temporary file; connections are per operation")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS measurements (
                event_id TEXT PRIMARY KEY, received_at TEXT NOT NULL, device_id TEXT NOT NULL,
                schema_version INTEGER NOT NULL CHECK(schema_version IN (1,2)),
                temperature REAL NOT NULL CHECK(temperature BETWEEN -40 AND 80),
                humidity REAL NOT NULL CHECK(humidity BETWEEN 0 AND 100),
                light INTEGER NOT NULL CHECK(light BETWEEN 0 AND 1023),
                comfort INTEGER NOT NULL CHECK(comfort BETWEEN 1 AND 5),
                thermal INTEGER CHECK(thermal BETWEEN 1 AND 5),
                brightness INTEGER CHECK(brightness BETWEEN 1 AND 5),
                CHECK((schema_version=1 AND thermal IS NULL AND brightness IS NULL) OR
                      (schema_version=2 AND thermal IS NOT NULL AND brightness IS NOT NULL)))""")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS experiments (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, target INTEGER NOT NULL,
                    created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS experiment_sessions (
                    id TEXT PRIMARY KEY, experiment_id TEXT NOT NULL REFERENCES experiments(id),
                    device_id TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS experiment_sessions_active
                    ON experiment_sessions(device_id) WHERE ended_at IS NULL;
            """)
            db.execute("BEGIN IMMEDIATE")
            if "session_id" not in {column[1] for column in db.execute("PRAGMA table_info(measurements)")}:
                db.execute("ALTER TABLE measurements ADD COLUMN session_id TEXT REFERENCES experiment_sessions(id)")
            for table, columns in (
                ("measurements", {"claimed_session_id": "TEXT", "association_reason": "TEXT"}),
                ("experiment_sessions", {"participant_code": "TEXT", "condition_name": "TEXT",
                                         "adaptation_seconds": "INTEGER NOT NULL DEFAULT 0",
                                         "canceled": "INTEGER NOT NULL DEFAULT 0"}),
            ):
                present = {column[1] for column in db.execute(f"PRAGMA table_info({table})")}
                for name, definition in columns.items():
                    if name not in present:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
            db.execute("CREATE INDEX IF NOT EXISTS measurements_session ON measurements(session_id, received_at)")
            db.execute("CREATE INDEX IF NOT EXISTS measurements_time ON measurements(received_at, event_id)")
            research_local.initialize(db)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA foreign_keys = ON")
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def save(self, row):
        try:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT * FROM measurements WHERE event_id=?", (row["event_id"],)).fetchone()
                if old:
                    if not same_event(dict(old), row):
                        raise EventConflict()
                    return True
                row = dict(row, association_reason="missing_session")
                if row.get("claimed_session_id"):
                    row["association_reason"] = "session_unavailable"
                    session = db.execute("""SELECT id, started_at, adaptation_seconds FROM experiment_sessions s
                        WHERE id=? AND device_id=? AND ended_at IS NULL AND canceled=0
                        AND participant_code IS NOT NULL AND condition_name IS NOT NULL
                        AND (slot_id IS NULL OR NOT EXISTS (SELECT 1 FROM measurements m WHERE m.session_id=s.id))""",
                        (row["claimed_session_id"], row["device_id"])).fetchone()
                    if session:
                        ready_at = datetime.fromisoformat(session["started_at"]) + timedelta(seconds=session["adaptation_seconds"])
                        if ready_at <= datetime.fromisoformat(row["received_at"]):
                            row.update(session_id=session["id"], association_reason=None)
                names = list(row)
                db.execute(f"INSERT INTO measurements ({','.join(names)}) VALUES ({','.join('?' for _ in names)})", list(row.values()))
                return False
        except sqlite3.Error as exc:
            raise StorageError() from exc

    def query(self, filters, limit, offset):
        where, values = [], []
        for field, operator, key in [("received_at", ">=", "start"), ("received_at", "<=", "end"), ("device_id", "=", "device_id"), ("session_id", "=", "session_id")]:
            if key in filters:
                where.append(f"{field} {operator} ?")
                values.append(filters[key])
        where = ["m." + clause for clause in where]
        verified = "m.claimed_session_id = m.session_id AND s.canceled = 0"
        if filters.get("scope") == "unassigned":
            where.append(f"NOT COALESCE(({verified}), 0)")
        elif filters.get("scope") in ("assigned", "formal"):
            where.append(verified)
            if filters.get("scope") == "formal":
                where.extend(("s.slot_id IS NOT NULL", "s.ended_at IS NOT NULL"))
        sql = """SELECT m.*, s.participant_code, s.condition_name FROM measurements m
            LEFT JOIN experiment_sessions s ON m.session_id=s.id"""
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY received_at DESC, event_id DESC LIMIT ? OFFSET ?"
        try:
            with self.connect() as db:
                return [dict(r) for r in db.execute(sql, values + [limit, offset])]
        except sqlite3.Error as exc:
            raise StorageError() from exc

    def experiments(self):
        try:
            with self.connect() as db:
                db.execute("BEGIN")
                experiments = [dict(row) for row in db.execute("SELECT * FROM experiments ORDER BY created_at DESC, id DESC")]
                sessions = [dict(row) for row in db.execute("""SELECT s.*,
                    (SELECT count(*) FROM measurements m WHERE m.session_id=s.id
                     AND m.claimed_session_id=s.id AND s.canceled=0) AS completed
                    FROM experiment_sessions s ORDER BY started_at DESC, id DESC""")]
                return dict(experiments=experiments, sessions=sessions)
        except sqlite3.Error as exc:
            raise StorageError() from exc

    def create_experiment(self, row):
        try:
            with self.connect() as db:
                db.execute("INSERT INTO experiments VALUES (?, ?, ?, ?)",
                           (row["id"], row["name"], row["target"], utc_now()))
        except sqlite3.Error as exc:
            raise StorageError() from exc

    def start_session(self, row):
        try:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM research_plans WHERE experiment_id=?", (row["experiment_id"],)).fetchone():
                    raise SessionConflict()
                db.execute("""INSERT INTO experiment_sessions
                    (id, experiment_id, device_id, started_at, participant_code, condition_name, adaptation_seconds)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (row["id"], row["experiment_id"], row["device_id"], utc_now(),
                     row["participant_code"], row["condition_name"], row["adaptation_seconds"]))
        except sqlite3.IntegrityError as exc:
            raise SessionConflict() from exc
        except sqlite3.Error as exc:
            raise StorageError() from exc

    def end_session(self, session_id, cancel=False):
        try:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                return bool(db.execute("UPDATE experiment_sessions SET ended_at=?, canceled=? WHERE id=? AND ended_at IS NULL",
                                       (utc_now(), cancel, session_id)).rowcount)
        except sqlite3.Error as exc:
            raise StorageError() from exc

    def list_research_plans(self):
        try:
            with self.connect() as db:
                return [research_local.plan(row) for row in db.execute("SELECT * FROM research_plans")]
        except sqlite3.Error as exc:
            raise StorageError() from exc

    def get_research_plan(self, experiment):
        try:
            with self.connect() as db:
                db.execute("BEGIN")
                row = research_local.plan(db.execute("SELECT * FROM research_plans WHERE experiment_id=?",
                                                     (experiment,)).fetchone())
                return dict(plan=row, slots=research_local.get_slots(db, experiment)) if row else None
        except sqlite3.Error as exc:
            raise StorageError() from exc

    def change_research_plan(self, action, body):
        try:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                return research_local.change(db, action, body, utc_now())
        except (research_local.PlanConflict, sqlite3.IntegrityError) as exc:
            raise SessionConflict() from exc
        except sqlite3.Error as exc:
            raise StorageError() from exc


class SupabaseStore:
    def __init__(self, url, key):
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment or not key:
            raise ValueError("Configure SUPABASE_URL (https) and server-only SUPABASE_KEY")
        self.url = url.rstrip("/") + "/rest/v1/"
        self.key = key

    def call(self, method, params, body=None, resource="measurements"):
        headers = {"apikey": self.key, "Accept": "application/json"}
        # 新しい sb_secret_ キーは apikey のみ。旧 service_role JWT は Bearer も設定する。
        if not self.key.startswith("sb_secret_"):
            headers["Authorization"] = "Bearer " + self.key
        payload = None
        if body is not None:
            payload = json.dumps(body, allow_nan=False).encode()
            headers.update({"Content-Type": "application/json", "Prefer": "return=representation"})
        if method == "POST" and resource == "measurements":
            headers["Prefer"] += ",resolution=ignore-duplicates"
        req = Request(self.url + resource + "?" + urlencode(params), data=payload, headers=headers, method=method)
        try:
            with urlopen(req, timeout=20) as response:
                result = json.load(response)
            if not isinstance(result, list):
                raise StorageError()
            return result
        except HTTPError as exc:
            if exc.code == 409 and resource in ("experiment_sessions", "rpc/change_research_plan"):
                raise SessionConflict() from exc
            logging.getLogger(__name__).error("Supabase Data API returned HTTP %s for %s", exc.code, method)
            raise StorageError() from exc
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            logging.getLogger(__name__).error("Supabase Data API %s failed: %s", method, type(exc).__name__)
            raise StorageError() from exc

    def save(self, row):
        result = self.call("POST", {"on_conflict": "event_id"}, row)
        if result:
            return False
        old = self.call("GET", {"event_id": "eq." + row["event_id"], "select": "*", "limit": 1})
        if not old:
            raise StorageError()
        if not same_event(old[0], row):
            raise EventConflict()
        return True

    def query(self, filters, limit, offset):
        scope = filters.get("scope")
        fields = "*,formal_session:experiment_sessions!inner()" if scope == "formal" else "*"
        params = [("select", fields), ("order", "received_at.desc,event_id.desc")]
        for field, operator, key in [("received_at", "gte", "start"), ("received_at", "lte", "end"), ("device_id", "eq", "device_id"), ("session_id", "eq", "session_id")]:
            if key in filters:
                params.append((field, operator + "." + filters[key]))
        if scope == "formal":
            params.extend((("formal_session.slot_id", "not.is.null"), ("formal_session.ended_at", "not.is.null")))
        resource = {"unassigned": "measurement_review", "assigned": "verified_measurements",
                    "formal": "verified_measurements"}.get(scope, "measurements")
        return self.pages(resource, params, limit, offset)

    def pages(self, resource, params, limit=None, offset=0):
        # Supabase の既定最大行数 1000 に依存しないよう 500 件ずつ取得する。
        rows = []
        while limit is None or len(rows) < limit:
            size = 500 if limit is None else min(500, limit - len(rows))
            page = self.call("GET", params + [("limit", size), ("offset", offset + len(rows))], resource=resource)
            rows.extend(page)
            # サーバー側の最大行数が要求件数より少なくても、空ページまで継続する。
            if not page:
                break
        return rows

    def experiments(self):
        return dict(
            experiments=self.pages("experiments", [("order", "created_at.desc,id.desc")]),
            sessions=self.pages("experiment_progress", [("order", "started_at.desc,id.desc")]),
        )

    def create_experiment(self, row):
        self.call("POST", {}, row, "experiments")

    def start_session(self, row):
        self.call("POST", {}, row, "experiment_sessions")

    def end_session(self, session_id, cancel=False):
        return bool(self.call("PATCH", {"id": "eq." + session_id, "ended_at": "is.null"},
                              {"ended_at": utc_now(), "canceled": cancel}, "experiment_sessions"))

    def list_research_plans(self):
        return self.pages("research_plans", [("select", "experiment_id,config:configuration,version,frozen_at"),
                                              ("order", "experiment_id.asc")])

    def get_research_plan(self, experiment):
        selected = self.call("GET", {"select": "experiment_id,config:configuration,version,frozen_at",
                                     "experiment_id": "eq." + experiment}, resource="research_plans")
        if not selected:
            return None
        return dict(plan=selected[0], slots=self.pages("research_slot_progress", [
            ("experiment_id", "eq." + experiment), ("order", "participant_code.asc,ordinal.asc")]))

    def change_research_plan(self, action, body):
        rows = self.call("POST", {}, {"p_action": action, "p_data": body}, "rpc/change_research_plan")
        if len(rows) != 1:
            raise StorageError()
        return rows[0]
