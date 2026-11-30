import base64
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from openpyxl import load_workbook
from app import create_app, validate
from storage import StorageError, SupabaseStore


def payload():
    return dict(schema_version=2, event_id=str(uuid4()), device_id="uno-r4-01",
                temperature=25.5, humidity=50, light=520, comfort=4, thermal=3, brightness=2)


class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = dict(TESTING=True, SQLITE_PATH=str(Path(self.tmp.name) / "test.db"),
                           STORAGE_BACKEND="sqlite", INGEST_API_KEY="", DASHBOARD_PASSWORD="")
        self.app = create_app(self.config)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_original_routes_and_legacy_persistence(self):
        self.assertEqual(self.client.get("/").text, "Arduino Cloud Server is Running!")
        old = dict(temperature="24", humidity="60", light="123", sensory="5")
        self.assertEqual(self.client.post("/data", json=old).status_code, 200)
        restarted = create_app(self.config).test_client()
        row = restarted.get("/api/readings").json["rows"][0]
        self.assertEqual(row["comfort"], 5)
        self.assertIsNone(row["thermal"])
        self.assertIsNone(row["brightness"])

    def test_three_scores_and_retry_without_duplicates(self):
        data = payload()
        first = self.client.post("/data", json=data)
        self.assertFalse(first.json["duplicate"])
        second = self.client.post("/data", json=data)
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json["duplicate"])
        self.assertEqual(len(self.client.get("/api/readings").json["rows"]), 1)
        data["comfort"] = 1
        self.assertEqual(self.client.post("/data", json=data).status_code, 409)

    def test_invalid_values_never_saved(self):
        cases = [None, [], {}, "text"]
        for key, value in [("comfort", 0), ("thermal", 6), ("brightness", 2.5),
                           ("light", 1024), ("light", True), ("humidity", float("nan")),
                           ("temperature", float("inf")), ("event_id", "bad"),
                           ("device_id", "=cmd"), ("schema_version", 3), ("sensory", 1)]:
            data = payload()
            data[key] = value
            cases.append(data)
        data = payload()
        del data["thermal"]
        cases.append(data)
        for data in cases:
            with self.subTest(data=data):
                self.assertEqual(self.client.post("/data", json=data).status_code, 400)
        self.assertEqual(self.client.post("/data", data="{", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post("/data", data="x" * 5000).status_code, 413)
        self.assertEqual(self.client.get("/api/readings").json["rows"], [])

    def test_storage_failure_is_not_success(self):
        with patch.object(self.app.extensions["measurement_store"], "save", side_effect=StorageError):
            self.assertEqual(self.client.post("/data", json=payload()).status_code, 503)

    def test_authentication_separate_for_ingest_and_dashboard(self):
        self.app.config.update(INGEST_API_KEY="write-secret", DASHBOARD_PASSWORD="read-secret")
        self.assertEqual(self.client.post("/data", json=payload()).status_code, 401)
        self.assertEqual(self.client.post("/data", json=payload(), headers={"X-API-Key": "write-secret"}).status_code, 200)
        for route in ("/dashboard", "/api/readings", "/export.xlsx"):
            self.assertEqual(self.client.get(route).status_code, 401)
            auth = "Basic " + base64.b64encode(b"research:read-secret").decode()
            self.assertEqual(self.client.get(route, headers={"Authorization": auth}).status_code, 200)

    def test_queries_and_excel(self):
        for _ in range(3):
            self.client.post("/data", json=payload())
        first = self.client.get("/api/readings?limit=2").json
        second = self.client.get("/api/readings?limit=2&offset=2").json
        self.assertTrue(first["has_more"])
        self.assertFalse(second["has_more"])
        self.assertEqual(len(second["rows"]), 1)
        self.assertEqual(self.client.get("/api/readings?device_id=other").json["rows"], [])
        self.assertEqual(self.client.get("/api/readings?start=2099-01-01T00:00:00Z").json["rows"], [])
        for query in ("limit=501", "offset=-1", "start=2026-01-01", "start=2026-01-02T00:00:00Z&end=2026-01-01T00:00:00Z", "device_id=eq.bad%26x"):
            self.assertEqual(self.client.get("/api/readings?" + query).status_code, 400)
        response = self.client.get("/export.xlsx")
        book = load_workbook(BytesIO(response.data), data_only=True)
        self.assertEqual(book["環境データ"].max_row, 4)
        self.assertEqual(book["環境データ"]["I2"].value, 3)
        self.assertIn("lux", book["定義"]["A2"].value)

    def test_export_does_not_silently_truncate(self):
        with patch.object(self.app.extensions["measurement_store"], "query", return_value=[{}] * 10001):
            self.assertEqual(self.client.get("/export.xlsx").status_code, 413)

    def test_simultaneous_retries_only_create_one_record(self):
        from concurrent.futures import ThreadPoolExecutor
        data = payload()
        def submit(_):
            with self.app.test_client() as client:
                return client.post("/data", json=data).status_code
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(submit, range(8))), [200] * 8)
        self.assertEqual(len(self.client.get("/api/readings").json["rows"]), 1)

    def test_render_requires_persistent_backend_and_authentication(self):
        with patch.dict("os.environ", {"RENDER": "true"}):
            with self.assertRaises(RuntimeError):
                create_app(self.config, store=object())
            cloud = dict(self.config, STORAGE_BACKEND="supabase", ALLOW_LEGACY_INGEST=False)
            with self.assertRaises(RuntimeError):
                create_app(cloud, store=object())
            cloud["DASHBOARD_PASSWORD"] = "read-test"
            with self.assertRaises(RuntimeError):
                create_app(cloud, store=object())
            cloud["INGEST_API_KEY"] = "write-test"
            self.assertEqual(create_app(cloud, store=object()).test_client().get("/healthz").status_code, 200)


class SupabaseTests(unittest.TestCase):
    def test_request_headers_and_storage_errors(self):
        from urllib.error import URLError
        store = SupabaseStore("https://example.supabase.co", "sb_secret_example")
        with patch("storage.urlopen", side_effect=URLError("offline")) as mock:
            with self.assertRaises(StorageError):
                store.save(validate(payload()))
            req = mock.call_args.args[0]
            self.assertEqual(req.get_header("Apikey"), "sb_secret_example")
            self.assertIsNone(req.get_header("Authorization"))
            self.assertEqual(req.method, "POST")
            self.assertIn("on_conflict=event_id", req.full_url)

    def test_duplicate_is_checked_and_conflicting_data_rejected(self):
        from storage import EventConflict
        store = SupabaseStore("https://example.supabase.co", "jwt-example")
        row = validate(payload())
        with patch.object(store, "call", side_effect=[[], [row]]):
            self.assertTrue(store.save(row))
        bad = dict(row, light=0)
        with patch.object(store, "call", side_effect=[[], [bad]]):
            with self.assertRaises(EventConflict):
                store.save(row)

    def test_export_fetches_multiple_pages(self):
        store = SupabaseStore("https://example.supabase.co", "jwt-example")
        with patch.object(store, "call", side_effect=[[{}] * 500, [{}] * 500, [{}] * 20, []]) as call:
            self.assertEqual(len(store.query({}, 10001, 0)), 1020)
            self.assertIn(("offset", 1020), call.call_args.args[1])

    def test_server_row_cap_does_not_silently_truncate(self):
        store = SupabaseStore("https://example.supabase.co", "jwt-example")
        with patch.object(store, "call", side_effect=[[{}] * 100, [{}] * 100, []]):
            self.assertEqual(len(store.query({}, 501, 0)), 200)


if __name__ == "__main__":
    unittest.main()
