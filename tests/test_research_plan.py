from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
import unittest
from uuid import uuid4
from openpyxl import load_workbook

from app import create_app
from research_plan import DEFAULT, configuration, make_slots
from test_experiments import AUTH, INGEST


def verify_research_plan(app):
    client = app.test_client()
    suffix = uuid4().hex[:10]

    def post(path, body, expected):
        response = client.post(path, json=body, headers=AUTH)
        assert response.status_code == expected, (path.rsplit("/", 1)[-1], response.status_code)
        return response.json

    def get(path):
        response = client.get(path, headers=AUTH)
        assert response.status_code == 200, (path.rsplit("/", 1)[-1], response.status_code)
        return response.json

    experiment = post("/api/experiments", {"name":"TEST ONLY formal plan " + suffix, "target":1}, 201)
    path = "/api/research-plans/" + experiment["id"]
    assert get("/api/research-plans")["defaults"] == DEFAULT
    first_version = post(path, dict(DEFAULT, version=0), 200)["version"]
    assert first_version == 1
    assert post(path, dict(DEFAULT, version=0), 409)
    adjusted = dict(DEFAULT, version=first_version, brightness=["低", "中", "高い"])
    version = post(path, adjusted, 200)["version"]
    assert get(path)["plan"]["config"]["brightness"] == adjusted["brightness"]
    assert post(path + "/freeze", {"version":version}, 200)["total"] == 180
    assert post(path, dict(DEFAULT, version=version), 409)
    assert post(path + "/freeze", {"version":version}, 409)
    data = get(path)
    assert data["plan"]["frozen_at"] and data["progress"]["completed"] == 0
    assert [row["id"] for row in data["slots"]] == [row["id"] for row in get(path)["slots"]]
    assert len(data["progress"]["participants"]) == 10
    p = "P001"
    slots = [row for row in data["slots"] if row["participant_code"] == p]
    assert len(slots) == 18 and data["progress"]["participants"][p]["next_slot"]["id"] == slots[0]["id"]
    device = "staging-plan-" + suffix
    options = dict(slot_id=slots[0]["id"], device_id=device, adaptation_seconds=0)
    post("/api/sessions", dict(experiment_id=experiment["id"], device_id=device,
         participant_code=p, condition_name="bypass", adaptation_seconds=0), 409)
    post(path + "/start", dict(options, slot_id=slots[1]["id"]), 409)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda n: app.test_client().post(path + "/start",
            json=dict(options, device_id=device + str(n)), headers=AUTH), range(2)))
    assert sorted(row.status_code for row in responses) == [201, 409]
    winner = next((n,row) for n,row in enumerate(responses) if row.status_code == 201)
    active_device = device + str(winner[0])
    first = winner[1].json["id"]
    assert get(path)["progress"]["participants"][p]["next_slot"] is None

    def measurement(session, device_id):
        return dict(schema_version=2, event_id=str(uuid4()), session_id=session, device_id=device_id,
                    temperature=24, humidity=54, light=36, comfort=3, thermal=4, brightness=2)

    def send(item, status=200):
        response = client.post("/data", json=item, headers=INGEST)
        assert response.status_code == status
        return response.json

    old = measurement(first, active_device)
    send(old)
    send(measurement(first, active_device))
    assert len(get("/api/readings?session_id=" + first)["rows"]) == 1
    post("/api/sessions/" + first + "/end", {"cancel":True}, 200)
    data = get(path)
    assert data["progress"]["completed"] == 0
    assert data["progress"]["participants"][p]["next_slot"]["status"] == "invalid"

    second = post(path + "/start", options, 201)["id"]
    assert send(old)["duplicate"]
    send(measurement(first, device))
    send(measurement(second, device + "-wrong"))
    send(dict(measurement(second, device), humidity=101), 400)
    assert not get("/api/readings?session_id=" + second)["rows"]
    formal_event = measurement(second, device)
    send(formal_event)
    formal_query = "?device_id=" + device + "&scope=formal"
    assert get("/api/readings" + formal_query)["rows"] == []
    post("/api/sessions/" + second + "/end", {}, 200)
    post(path + "/start", options, 409)
    final = get(path)
    assert final["progress"]["completed"] == 1
    assert final["progress"]["participants"][p]["completed"] == 1
    assert final["progress"]["participants"][p]["next_slot"]["id"] == slots[1]["id"]
    assert not get("/api/readings?session_id=" + first)["rows"]
    rehearsal = post("/api/experiments", {"name":"TEST ONLY rehearsal " + suffix, "target":1}, 201)["id"]
    rehearsal_session = post("/api/sessions", dict(experiment_id=rehearsal, device_id=device,
        participant_code=p, condition_name="preliminary", adaptation_seconds=0), 201)["id"]
    sleep(1)  # The test runner and hosted database use different clocks.
    send(measurement(rehearsal_session, device))
    post("/api/sessions/" + rehearsal_session + "/end", {}, 200)
    assert len(get("/api/readings?device_id=" + device + "&scope=assigned")["rows"]) == 2
    formal_rows = get("/api/readings" + formal_query)["rows"]
    assert [row["event_id"] for row in formal_rows] == [formal_event["event_id"]]
    assert get("/api/analysis?device_id=" + device)["analyzed_rows"] == 1
    report = client.get("/export.xlsx" + formal_query, headers=AUTH)
    assert report.status_code == 200
    book = load_workbook(BytesIO(report.data))
    try:
        columns, row = list(book.worksheets[0].values)
        assert dict(zip(columns, row))["event_id"] == formal_event["event_id"]
    finally:
        book.close()
    return path, slots[1]["id"]


class ResearchPlanTests(unittest.TestCase):
    def test_default_matrix_balanced_and_stable(self):
        slots = make_slots(configuration(DEFAULT), "test")
        self.assertEqual(slots, make_slots(configuration(DEFAULT), "test"))
        expected = set(product(DEFAULT["temperatures"], DEFAULT["brightness"], (1, 2)))
        orders = Counter()
        for participant in DEFAULT["participants"]:
            rows = [slot for slot in slots if slot["participant_code"] == participant]
            self.assertEqual({(r["temperature"],r["brightness"],r["repeat"]) for r in rows}, expected)
            order = tuple(r["temperature"] for r in rows[::6])
            self.assertEqual(len(set(order)), 3)
            for i, temperature in enumerate(order):
                self.assertEqual({r["temperature"] for r in rows[i*6:(i+1)*6]}, {temperature})
            orders[order] += 1
        self.assertEqual(len(orders), 6)
        self.assertLessEqual(max(orders.values()) - min(orders.values()), 1)
        for position in range(3):
            counts = Counter()
            for order, count in orders.items():
                counts[order[position]] += count
            self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        for bad in (dict(DEFAULT, temperatures=[18,18]), dict(DEFAULT, repeats=True),
                    dict(DEFAULT, participants=["P001","P001"]), dict(DEFAULT, brightness=[" "])):
            with self.assertRaises(ValueError):
                configuration(bad)

    def test_full_plan_and_persistence_after_restart(self):
        with TemporaryDirectory() as temp:
            config = dict(TESTING=True, SQLITE_PATH=str(Path(temp) / "test.db"),
                          DASHBOARD_PASSWORD="test", INGEST_API_KEY="test")
            path, next_slot = verify_research_plan(create_app(config))
            restarted = create_app(config).test_client()
            response = restarted.get(path, headers=AUTH)
            self.assertEqual(response.json["progress"]["participants"]["P001"]["next_slot"]["id"], next_slot)

    def test_provisional_experiment_cannot_be_converted(self):
        with TemporaryDirectory() as temp:
            client = create_app(dict(TESTING=True, SQLITE_PATH=str(Path(temp) / "test.db"))).test_client()
            experiment = client.post("/api/experiments", json={"name":"test", "target":1}).json["id"]
            session = dict(experiment_id=experiment, device_id="preliminary", participant_code="P001",
                           condition_name="preliminary", adaptation_seconds=0)
            self.assertEqual(client.post("/api/sessions", json=session).status_code, 201)
            self.assertEqual(client.post("/api/research-plans/" + experiment, json=dict(DEFAULT, version=0)).status_code, 409)
