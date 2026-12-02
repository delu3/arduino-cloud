"""専用の Supabase 検証プロジェクトで Flask と本物の Data API を結合テストする。"""
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from app import create_app
from storage import StorageError, SupabaseStore
from test_experiments import INGEST, verify_workflow
from test_research_plan import verify_research_plan

STAGING_URL = "https://namjlrssqawapfdzygph.supabase.co"


class LostResponseStore(SupabaseStore):
    def save(self, row):
        duplicate = super().save(row)
        if not duplicate:
            raise StorageError()
        return True


def verify_public_denial(publishable):
    for resource in ("measurements", "experiment_progress", "verified_measurements", "measurement_review",
                     "research_plans", "research_slots", "research_slot_progress"):
        request = Request(f"{STAGING_URL}/rest/v1/{resource}?limit=1", headers={"apikey": publishable})
        try:
            with urlopen(request, timeout=15):
                raise AssertionError(f"Public access unexpectedly granted to {resource}")
        except HTTPError as exc:
            assert exc.code in (401, 403), (resource, exc.code)


def main():
    key = os.environ.get("STAGING_SUPABASE_KEY")
    publishable = os.environ.get("STAGING_SUPABASE_PUBLISHABLE")
    if not key or not publishable:
        raise SystemExit("検証用のサービスキーと公開可能キーが必要です。")
    store = SupabaseStore(STAGING_URL, key)
    config = dict(TESTING=True, STORAGE_BACKEND="supabase", DASHBOARD_PASSWORD="test", INGEST_API_KEY="test")
    app = create_app(config, store)
    verify_workflow(app, uuid4().hex[:12])
    verify_research_plan(app)
    verify_public_denial(publishable)
    client = create_app(config, LostResponseStore(STAGING_URL, key)).test_client()
    event = dict(schema_version=2, event_id=str(uuid4()), device_id="staging-lost-response",
                 temperature=24, humidity=45, light=230, comfort=4, thermal=3, brightness=2)
    assert client.post("/data", json=event, headers=INGEST).status_code == 503
    retry = client.post("/data", json=event, headers=INGEST)
    assert retry.status_code == 200 and retry.json["duplicate"]
    rows = store.call("GET", {"event_id": "eq." + event["event_id"]})
    assert len(rows) == 1 and rows[0]["session_id"] is None
    print("PASS: hosted Supabase workflow, public denial and lost-response replay; staging only")


if __name__ == "__main__":
    main()
