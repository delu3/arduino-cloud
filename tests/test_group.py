from io import BytesIO
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from openpyxl import load_workbook
from app import create_app
from group_mode import PEOPLE, SLOTS, PLAN, load, summary, commit, Conflict


class GroupTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = create_app(dict(TESTING=True, STORAGE_BACKEND="sqlite", SQLITE_PATH=temp.name+"/test.db",
                              DEMO_MODE=True, DASHBOARD_PASSWORD="", INGEST_API_KEY="fixture"))
        self.c = app.test_client()
        self.store = app.extensions["measurement_store"]

    def post(self, path, status=200, **d):
        res = self.c.post("/group/"+path, json=d, headers={"X-API-Key":"fixture"})
        self.assertEqual(res.status_code, status, res.data)
        return res.json

    def arm(self, slot="1-1"):
        r = self.post("arm", revision=load(self.store)[0], slot=slot, device_id="test")
        return dict(r, schema_version=2, event_id=str(uuid4()), temperature=18.5, humidity=45, light=123)

    def test_all_slots_and_excel(self):
        self.assertEqual(PLAN, [(18,"低中高"),(23,"中高低"),(28,"高低中"),(23,"高中低"),(28,"低高中"),(18,"中低高")])
        rows = []
        for k in SLOTS:
            payload = self.arm(k)
            self.assertEqual(self.post("data", **payload)["slot"], k)
            rows.extend([[k,payload["event_id"],p,[1,3,5]] for p in PEOPLE])
            if len(rows)==30:
                self.post("scores", rows=rows, revision=load(self.store)[0])
                rows = []
        self.assertEqual(summary(load(self.store)[1], SLOTS), dict(done=180,env=18,missing=0,absent=0))
        book = load_workbook(BytesIO(self.c.get("/group/export.xlsx").data))
        env, people = [list(sheet.values)[1:] for sheet in book]
        self.assertEqual((len(env),len(people)),(18,180))
        for i,row in enumerate(people):
            self.assertEqual(row[:8], env[i//10][:8])
            self.assertEqual(row[-3:], (1,3,5))
        with self.store.connect() as db:
            self.assertEqual(db.execute("select count(*) from measurements").fetchone()[0],0)

    def test_late_cancel_and_retry(self):
        self.post("arm",409,revision=0,slot="1-2",device_id="test")
        old = self.arm()
        self.post("cancel", slot="1-1",round_id=old["round_id"])
        current = self.arm()
        self.post("data",409,**old)
        self.post("data",409,**dict(current,device_id="other"))
        self.post("data",**current)
        self.arm("1-2")
        self.assertTrue(self.post("data",**current)["duplicate"])
        self.post("data",409,**dict(current,humidity=33))
        self.post("data",409,**dict(current,event_id=str(uuid4())))
        self.assertEqual(summary(load(self.store)[1],SLOTS)["env"],1)

    def test_missing_absence_conflicts(self):
        d = self.arm()
        self.post("data",**d)
        row = ["1-1",d["event_id"],"P001",[2,None,3]]
        other = ["1-1",d["event_id"],"P002","欠席"]
        self.post("scores",409,rows=[row,row],revision=2)
        self.post("scores",409,rows=[["1-2",*row[1:]]],revision=2)
        self.post("scores",400,rows=[other,row[:3]+[[1,6,3]]],revision=2)
        self.post("scores",rows=[row,other],revision=2)
        self.assertEqual(summary(load(self.store)[1],SLOTS),dict(env=1,done=0,absent=1,missing=179))
        self.post("scores",409,rows=[row],revision=2)
        with self.assertRaises(Conflict):
            commit(self.store,2,{})
        for rev in [3,4]:
            self.post("scores",rows=[row[:3]+[[2,3,4]]],revision=rev)
        self.assertEqual(summary(load(self.store)[1],SLOTS)["done"],1)

    def test_validation(self):
        d = self.arm()
        self.assertEqual(self.c.post("/group/data",json=d).status_code,401)
        for extra in [dict(light=1024),dict(humidity=-1),dict(comfort=3),dict(temperature=True)]:
            self.post("data",400,**dict(d,**extra))
        self.assertEqual(load(self.store)[0],1)

    def test_supabase_adapter_and_auth(self):
        from unittest.mock import Mock
        from storage import SupabaseStore
        store = Mock(spec=SupabaseStore)
        store.call.side_effect = [[dict(revision=0,payload={})], [dict(revision=1)], []]
        app = create_app(dict(TESTING=True,DASHBOARD_PASSWORD="fixture"), store=store)
        client = app.test_client()
        for path in ["/group","/group/export.xlsx"]:
            self.assertEqual(client.get(path).status_code,401)
        self.assertEqual(client.post("/group/arm",json={}).status_code,401)
        app.config["DEMO_MODE"]=True
        self.assertEqual(client.get("/group").status_code,403)
        store.call.assert_not_called()
        self.assertEqual(load(store),(0,{}))
        commit(store,0,{"1-1": {}})
        store.call.assert_called_with("PATCH",{"protocol":"eq.group-v1","revision":"eq.0"},
                                      {"revision":1,"payload":{"1-1":{}}},resource="group_runs")
        with self.assertRaises(Conflict):
            commit(store,0,{})
