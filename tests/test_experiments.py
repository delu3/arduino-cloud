from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
from pathlib import Path
import sqlite3
import tempfile
from time import sleep
import unittest
from uuid import uuid4

from openpyxl import load_workbook

from app import create_app
from storage import SQLiteStore, StorageError

AUTH = {"Authorization": "Basic cmVzZWFyY2g6dGVzdA=="}
INGEST = {"X-API-Key": "test"}


def verify_workflow(app, suffix, wait=sleep):
    client = app.test_client()
    device = "staging-" + suffix
    experiment = client.post("/api/experiments", json={"name": "TEST ONLY " + suffix, "target": 3}, headers=AUTH)
    assert experiment.status_code == 201, experiment.status_code
    start_body = {"experiment_id": experiment.json["id"], "device_id": device,
                  "participant_code": "P-test", "condition_name": "=TEST ONLY", "adaptation_seconds": 2}

    def reading(score, session=None):
        row = dict(schema_version=2, event_id=str(uuid4()), device_id=device,
                   temperature=22 + score, humidity=42 + score, light=200 + score,
                   comfort=score, thermal=score, brightness=score)
        if session:
            row["session_id"] = session
        return row

    def upload(row):
        return client.post("/data", json=row, headers=INGEST)

    def fetch(path):
        response = client.get(path, headers=AUTH)
        assert response.status_code == 200, (path, response.status_code)
        return response.json

    def finish(session, cancel=False):
        return client.post("/api/sessions/" + session + "/end", json={"cancel": cancel}, headers=AUTH)

    before = reading(2)
    assert upload(before).status_code == 200
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: app.test_client().post("/api/sessions", json=start_body, headers=AUTH), range(2)))
    assert sorted(response.status_code for response in responses) == [201, 409]
    session = next(response.json["id"] for response in responses if response.status_code == 201)
    query = "?session_id=" + session
    assert upload(before).json["duplicate"]
    assert upload(reading(2, session)).status_code == 200
    assert fetch("/api/readings" + query)["rows"] == []
    wait(2.1)
    items = [reading(score, session) for score in (1, 2, 3)]
    invalid = dict(items[0], humidity=101)
    assert upload(invalid).status_code == 400
    for item in items:
        assert upload(item).status_code == 200
    assert upload(items[0]).json["duplicate"]
    assert upload(dict(items[0], comfort=5)).status_code == 409
    assert upload({k: v for k, v in items[0].items() if k != "session_id"}).status_code == 409
    assert client.post("/api/sessions/" + session + "/end", headers=AUTH).status_code == 400
    assert finish(session).status_code == 200
    late = reading(4, session)
    second_body = dict(start_body, condition_name="TEST ONLY next condition", adaptation_seconds=0)
    second_response = client.post("/api/sessions", json=second_body, headers=AUTH)
    assert second_response.status_code == 201
    second = second_response.json["id"]
    assert upload(late).status_code == 200
    assert upload(late).json["duplicate"]
    assert upload(items[0]).json["duplicate"]
    assert fetch("/api/readings?session_id=" + second)["rows"] == []
    assert upload(reading(4, second)).status_code == 200
    assert finish(second, cancel=True).status_code == 200
    assert upload(reading(4, second)).status_code == 200
    assert upload(dict(reading(3, session), device_id=device + "-different")).status_code == 200
    sessions = fetch("/api/experiments")["sessions"]
    assert next(row for row in sessions if row["id"] == session)["completed"] == 3
    assert next(row for row in sessions if row["id"] == second)["completed"] == 0
    assert fetch("/api/readings?session_id=" + second)["rows"] == []
    scoped = fetch("/api/readings" + query)["rows"]
    assert {row["event_id"] for row in scoped} == {item["event_id"] for item in items}
    assert all(row["participant_code"] == "P-test" and row["condition_name"] == "=TEST ONLY" for row in scoped)
    review = fetch("/api/readings?scope=unassigned&device_id=" + device)["rows"]
    assert len(review) == 5
    assert any(row["event_id"] == late["event_id"] and row["session_id"] is None for row in review)
    stats = fetch("/api/analysis" + query)
    assert stats["analyzed_rows"] == 3 and stats["correlations"][0]["rho"] == 1
    report = client.get("/export.xlsx" + query, headers=AUTH)
    assert report.status_code == 200
    workbook = load_workbook(BytesIO(report.data))
    sheet = workbook["環境データ"]
    columns = {cell.value: cell.column for cell in sheet[1]}
    assert [sheet.cell(i, columns["session_id"]).value for i in range(2, 5)] == [session] * 3
    condition = sheet.cell(2, columns["condition_name"])
    assert condition.value == "=TEST ONLY" and condition.data_type == "s"
    workbook.close()
    assert client.get("/dashboard", headers=AUTH).status_code == 200
    assert client.post("/api/experiments", json={"name":"denied", "target":1}).status_code == 401


class ExperimentTests(unittest.TestCase):
    def test_local_workflow(self):
        with tempfile.TemporaryDirectory() as path:
            app = create_app(dict(TESTING=True, SQLITE_PATH=path + "/test.db",
                                  DASHBOARD_PASSWORD="test", INGEST_API_KEY="test"))
            verify_workflow(app, uuid4().hex[:12])

    def test_upload_can_retry_after_response_lost_after_commit(self):
        class LostResponseStore(SQLiteStore):
            lose_response = True

            def save(self, event):
                duplicate = super().save(event)
                if self.lose_response:
                    self.lose_response = False
                    raise StorageError()
                return duplicate

        with tempfile.TemporaryDirectory() as path:
            store = LostResponseStore(Path(path) / "test.db")
            client = create_app(dict(TESTING=True, DASHBOARD_PASSWORD="test", INGEST_API_KEY="test"), store).test_client()
            body = dict(schema_version=2, event_id=str(uuid4()), device_id="staging-offline",
                        temperature=20, humidity=40, light=100, comfort=3, thermal=3, brightness=3)
            assert client.post("/data", json=body, headers=INGEST).status_code == 503
            retry = client.post("/data", json=body, headers=INGEST)
            assert retry.status_code == 200 and retry.json["duplicate"]
            assert len(store.query(dict(device_id=body["device_id"]), 2, 0)) == 1

    def test_migration_preserves_old_rows_as_review_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("""CREATE TABLE measurements(event_id TEXT PRIMARY KEY, received_at TEXT,
                    device_id TEXT, schema_version INTEGER, temperature REAL, humidity REAL, light INTEGER,
                    comfort INTEGER, thermal INTEGER, brightness INTEGER)""")
                db.execute("INSERT INTO measurements VALUES (?, ?, ?, 1, 23, 45, 97, 3, NULL, NULL)",
                           (str(uuid4()), "2026-11-30T00:00:00+00:00", "legacy"))
            store = SQLiteStore(path)
            rows = store.query(dict(scope="unassigned"), 2, 0)
            assert len(rows) == 1 and rows[0]["temperature"] == 23 and rows[0]["thermal"] is None
            assert store.query(dict(scope="assigned"), 2, 0) == []
