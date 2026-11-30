"""実測用とは別の SQLite ファイルで画面を確認する。外部には送信しない。"""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid5, NAMESPACE_DNS

from app import create_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("work/demo.db"))
    parser.add_argument("--port", type=int, default=5051)
    args = parser.parse_args()
    app = create_app({"STORAGE_BACKEND": "sqlite", "SQLITE_PATH": str(args.db),
                      "DEMO_MODE": True, "INGEST_API_KEY": "", "DASHBOARD_PASSWORD": ""})
    store = app.extensions["measurement_store"]
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(120):
        store.save(dict(event_id=str(uuid5(NAMESPACE_DNS, "uno-r4-demo-only-" + str(i))),
                        received_at=(start + timedelta(minutes=10*i)).isoformat(timespec="microseconds"),
                        device_id="demo-only", schema_version=1 if i % 10 == 0 else 2,
                        temperature=round(20 + (i % 24) * .3, 1), humidity=40+i % 25,
                        light=200+i*5, comfort=1+i % 5,
                        thermal=None if i % 10 == 0 else 1+(i//3) % 5,
                        brightness=None if i % 10 == 0 else 1+(i//6) % 5))
    print("模擬データのみ。実測用 DB と区別してください。")
    print(f"画面: http://127.0.0.1:{args.port}/dashboard", flush=True)
    app.run(host="127.0.0.1", port=args.port, debug=False)


if __name__ == "__main__":
    main()
