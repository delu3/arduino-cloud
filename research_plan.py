"""正式実験の計画と順序。保存済みスロットは読み取り時に再生成しない。"""
from collections import defaultdict
from itertools import permutations, product
from random import Random
import math
import re
from uuid import UUID, uuid4

from flask import Blueprint, jsonify, request

from storage import SessionConflict, StorageError

DEFAULT = {
    "participants": [f"P{i:03d}" for i in range(1, 11)],
    "temperatures": [18, 23, 28],
    "brightness": ["低", "中", "高"],
    "repeats": 2,
}


def configuration(body):
    if not isinstance(body, dict):
        raise ValueError()
    participants, temperatures, brightness, repeats = (body.get(key) for key in DEFAULT)
    if not isinstance(participants, list) or not 1 <= len(participants) <= 50:
        raise ValueError()
    if any(not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", item) for item in participants):
        raise ValueError()
    if not isinstance(temperatures, list) or not 1 <= len(temperatures) <= 4:
        raise ValueError()
    if any(type(item) not in (int, float) or not math.isfinite(item) or not 0 <= item <= 50 for item in temperatures):
        raise ValueError()
    if not isinstance(brightness, list) or not 1 <= len(brightness) <= 8:
        raise ValueError()
    if any(not isinstance(item, str) or not 1 <= len(item.strip()) <= 24 or any(ord(c) < 32 for c in item)
           for item in brightness):
        raise ValueError()
    brightness = [item.strip() for item in brightness]
    if any(len(set(items)) != len(items) for items in (participants, temperatures, brightness)):
        raise ValueError()
    if type(repeats) is not int or not 1 <= repeats <= 8:
        raise ValueError()
    if len(participants) * len(temperatures) * len(brightness) * repeats > 10000:
        raise ValueError()
    return dict(participants=participants, temperatures=temperatures, brightness=brightness, repeats=repeats)


def make_slots(config, seed):
    rng = Random(seed)
    first, *rest = config["temperatures"]
    groups = []
    for tail in permutations(rest):
        order = (first, *tail)
        rotations = [order[i:] + order[:i] for i in range(len(order))]
        rng.shuffle(rotations)
        groups.append(rotations)
    rng.shuffle(groups)
    orders = [order for group in groups for order in group]
    participants = list(config["participants"])
    rng.shuffle(participants)
    slots = []
    for index, participant in enumerate(participants):
        position = 0
        for temperature in orders[index % len(orders)]:
            runs = list(product(config["brightness"], range(1, config["repeats"] + 1)))
            rng.shuffle(runs)
            for brightness, repeat in runs:
                position += 1
                slots.append(dict(participant_code=participant, ordinal=position, temperature=temperature,
                                  brightness=brightness, repeat=repeat))
    return slots


def summarize(slots):
    groups = defaultdict(list)
    for row in slots:
        groups[row["participant_code"]].append(row)
    participants = {}
    for code, rows in groups.items():
        ordered = sorted(rows, key=lambda row: row["ordinal"])
        upcoming = next((row for row in ordered if row["status"] != "complete"), None)
        participants[code] = dict(total=len(rows), completed=sum(row["status"] == "complete" for row in rows),
                                  next_slot=upcoming if upcoming and upcoming["status"] != "active" else None)
    return dict(total=len(slots), completed=sum(row["status"] == "complete" for row in slots),
                participants=participants)


def research_routes(store, protected):
    router = Blueprint("research_plan", __name__)

    @router.get("/api/research-plans")
    @protected
    def get_plans():
        return jsonify(plans=store.list_research_plans(), defaults=DEFAULT)

    @router.get("/api/research-plans/<uuid:experiment>")
    @protected
    def get_plan(experiment):
        data = store.get_research_plan(str(experiment))
        if data is None:
            return jsonify(message="正式実験の計画がありません。"), 404
        data["progress"] = summarize(data["slots"])
        return jsonify(data)

    @router.post("/api/research-plans/<uuid:experiment>")
    @protected
    def update_plan(experiment):
        try:
            body = request.get_json(silent=True)
            config = configuration(body)
            version = body.get("version")
            if type(version) is not int or not 0 <= version <= 1000000:
                raise ValueError()
        except (ValueError, OverflowError, TypeError):
            return jsonify(message="被試者、条件、反復数を確認してください。"), 400
        return jsonify(store.change_research_plan("save", dict(experiment_id=str(experiment),
                       config=config, version=version)))

    @router.post("/api/research-plans/<uuid:experiment>/freeze")
    @protected
    def freeze(experiment):
        body = request.get_json(silent=True)
        data = store.get_research_plan(str(experiment))
        if not data or not isinstance(body, dict) or data["plan"]["version"] != body.get("version"):
            raise SessionConflict()
        seed = str(uuid4())
        slots = make_slots(data["plan"]["config"], seed)
        return jsonify(store.change_research_plan("freeze", dict(experiment_id=str(experiment),
                       version=body["version"], seed=seed, slots=slots)))

    @router.post("/api/research-plans/<uuid:experiment>/start")
    @protected
    def start(experiment):
        try:
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                raise ValueError()
            slot = str(UUID(str(body.get("slot_id"))))
            device = body.get("device_id")
            duration = body.get("adaptation_seconds")
            if not isinstance(device, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", device):
                raise ValueError()
            if type(duration) is not int or not 0 <= duration <= 3600:
                raise ValueError()
        except ValueError:
            return jsonify(message="実験枠、端末 ID、環境適応時間を確認してください。"), 400
        return jsonify(store.change_research_plan("start", dict(experiment_id=str(experiment),
                       slot_id=slot, session_id=str(uuid4()), device_id=device, adaptation_seconds=duration))), 201

    return router
