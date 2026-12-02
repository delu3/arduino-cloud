"""SQLite による正式実験計画のローカル実装。"""
import json
from uuid import uuid4


class PlanConflict(Exception):
    pass


def initialize(db):
    for schema in (
        """CREATE TABLE IF NOT EXISTS research_plans (
            experiment_id TEXT PRIMARY KEY REFERENCES experiments(id),
            configuration TEXT NOT NULL, version INTEGER NOT NULL, seed TEXT, frozen_at TEXT)""",
        """CREATE TABLE IF NOT EXISTS research_slots (
            id TEXT PRIMARY KEY, experiment_id TEXT NOT NULL REFERENCES research_plans(experiment_id),
            participant_code TEXT NOT NULL, ordinal INTEGER NOT NULL, temperature REAL NOT NULL,
            brightness TEXT NOT NULL, repeat INTEGER NOT NULL,
            UNIQUE(experiment_id,participant_code,ordinal),
            UNIQUE(experiment_id,participant_code,temperature,brightness,repeat))""",
    ):
        db.execute(schema)
    if "slot_id" not in {column[1] for column in db.execute("PRAGMA table_info(experiment_sessions)")}:
        db.execute("ALTER TABLE experiment_sessions ADD COLUMN slot_id TEXT REFERENCES research_slots(id)")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS experiment_sessions_active_slot
        ON experiment_sessions(slot_id) WHERE slot_id IS NOT NULL AND ended_at IS NULL""")
    db.execute("""CREATE INDEX IF NOT EXISTS experiment_sessions_slot_history
        ON experiment_sessions(slot_id,started_at DESC,id DESC)""")


def plan(row):
    if row is None:
        return None
    result = dict(row)
    result["config"] = json.loads(result.pop("configuration"))
    return result


def get_slots(db, experiment):
    return [dict(row) for row in db.execute("""
        SELECT slot.*, latest.id AS session_id,
               CASE WHEN latest.id IS NULL THEN 'pending'
                    WHEN latest.ended_at IS NULL THEN 'active'
                    WHEN latest.canceled OR NOT EXISTS (SELECT 1 FROM measurements m
                      WHERE m.session_id=latest.id AND m.claimed_session_id=latest.id) THEN 'invalid'
                    ELSE 'complete' END AS status
        FROM research_slots slot
        LEFT JOIN experiment_sessions latest ON latest.id = (
            SELECT s.id FROM experiment_sessions s WHERE s.slot_id=slot.id
            ORDER BY s.started_at DESC, s.id DESC LIMIT 1)
        WHERE slot.experiment_id=?
        ORDER BY slot.participant_code,slot.ordinal
    """, (experiment,))]


def change(db, action, body, now):
    experiment = body["experiment_id"]
    if not db.execute("SELECT 1 FROM experiments WHERE id=?", (experiment,)).fetchone():
        raise PlanConflict()
    current = plan(db.execute("SELECT * FROM research_plans WHERE experiment_id=?", (experiment,)).fetchone())
    if action == "save":
        version = current["version"] if current else 0
        if (current and current["frozen_at"]) or version != body["version"]:
            raise PlanConflict()
        if db.execute("SELECT 1 FROM experiment_sessions WHERE experiment_id=? AND slot_id IS NULL",
                      (experiment,)).fetchone():
            raise PlanConflict()
        db.execute("""INSERT INTO research_plans (experiment_id,configuration,version) VALUES (?,?,?)
                   ON CONFLICT(experiment_id) DO UPDATE SET configuration=excluded.configuration,version=excluded.version""",
                   (experiment, json.dumps(body["config"], ensure_ascii=False), version + 1))
        return {"version": version + 1}
    if action == "freeze":
        if not current or current["frozen_at"] or current["version"] != body["version"]:
            raise PlanConflict()
        rows = body["slots"]
        db.executemany("INSERT INTO research_slots VALUES (?,?,?,?,?,?,?)",
                       [(str(uuid4()), experiment, r["participant_code"], r["ordinal"],
                         r["temperature"], r["brightness"], r["repeat"]) for r in rows])
        db.execute("UPDATE experiments SET target=? WHERE id=?", (len(rows), experiment))
        db.execute("UPDATE research_plans SET frozen_at=?,seed=? WHERE experiment_id=?",
                   (now, body["seed"], experiment))
        return {"total": len(rows)}
    if not current or not current["frozen_at"]:
        raise PlanConflict()
    slots = get_slots(db, experiment)
    slot = next((row for row in slots if row["id"] == body["slot_id"]), None)
    if slot is None or slot["status"] not in ("pending", "invalid"):
        raise PlanConflict()
    first = next(row for row in slots if row["participant_code"] == slot["participant_code"]
                 and row["status"] != "complete")
    if first["id"] != slot["id"]:
        raise PlanConflict()
    condition = f'{slot["temperature"]:g} ℃ / 明るさ {slot["brightness"]} / 反復 {slot["repeat"]}'
    db.execute("""INSERT INTO experiment_sessions
        (id,experiment_id,device_id,started_at,participant_code,condition_name,adaptation_seconds,slot_id)
        VALUES (?,?,?,?,?,?,?,?)""",
        (body["session_id"],experiment,body["device_id"],now,slot["participant_code"],condition,
         body["adaptation_seconds"],slot["id"]))
    return {"id": body["session_id"]}