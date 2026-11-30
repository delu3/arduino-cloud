"""SQLite と Supabase REST の共通保存層。クラウド障害時の暗黙のローカル退避はしない。"""
import json
import logging
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen


class StorageError(Exception):
    pass


class EventConflict(Exception):
    pass


def same_event(existing, incoming):
    return all(existing.get(k) == v for k, v in incoming.items() if k != "received_at")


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
            db.execute("CREATE INDEX IF NOT EXISTS measurements_time ON measurements(received_at, event_id)")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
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
                names = list(row)
                db.execute(f"INSERT INTO measurements ({','.join(names)}) VALUES ({','.join('?' for _ in names)})", list(row.values()))
                return False
        except sqlite3.Error as exc:
            raise StorageError() from exc

    def query(self, filters, limit, offset):
        where, values = [], []
        for field, operator, key in [("received_at", ">=", "start"), ("received_at", "<=", "end"), ("device_id", "=", "device_id")]:
            if key in filters:
                where.append(f"{field} {operator} ?")
                values.append(filters[key])
        sql = "SELECT * FROM measurements" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY received_at DESC, event_id DESC LIMIT ? OFFSET ?"
        try:
            with self.connect() as db:
                return [dict(r) for r in db.execute(sql, values + [limit, offset])]
        except sqlite3.Error as exc:
            raise StorageError() from exc


class SupabaseStore:
    def __init__(self, url, key):
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment or not key:
            raise ValueError("Configure SUPABASE_URL (https) and server-only SUPABASE_KEY")
        self.url = url.rstrip("/") + "/rest/v1/measurements"
        self.key = key

    def call(self, method, params, body=None):
        headers = {"apikey": self.key, "Accept": "application/json"}
        # 新しい sb_secret_ キーは apikey のみ。旧 service_role JWT は Bearer も設定する。
        if not self.key.startswith("sb_secret_"):
            headers["Authorization"] = "Bearer " + self.key
        payload = None
        if body is not None:
            payload = json.dumps(body, allow_nan=False).encode()
            headers.update({"Content-Type": "application/json", "Prefer": "resolution=ignore-duplicates,return=representation"})
        req = Request(self.url + "?" + urlencode(params), data=payload, headers=headers, method=method)
        try:
            with urlopen(req, timeout=20) as response:
                result = json.load(response)
            if not isinstance(result, list):
                raise StorageError()
            return result
        except HTTPError as exc:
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
        params = [("select", "*"), ("order", "received_at.desc,event_id.desc")]
        for field, operator, key in [("received_at", "gte", "start"), ("received_at", "lte", "end"), ("device_id", "eq", "device_id")]:
            if key in filters:
                params.append((field, operator + "." + filters[key]))
        # Supabase の既定最大行数 1000 に依存しないよう 500 件ずつ取得する。
        rows = []
        while len(rows) < limit:
            size = min(500, limit - len(rows))
            page = self.call("GET", params + [("limit", size), ("offset", offset + len(rows))])
            rows.extend(page)
            # サーバー側の最大行数が要求件数より少なくても、空ページまで継続する。
            if not page:
                break
        return rows
