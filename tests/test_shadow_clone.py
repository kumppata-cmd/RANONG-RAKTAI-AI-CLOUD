"""29 พ.ย. 2569 — 🪞 เงาสอง (Digital Clone): snapshot · matcher · backtest · shadow-mode pipeline (fake DB, no psycopg2)."""
import json
import unittest
from datetime import date, datetime, timedelta

from hd_module import shadow_clone as sc


class SnapshotTest(unittest.TestCase):
    at = datetime(2026, 11, 20, 10, 0)

    def test_latest_non_null_before_at_and_hb_delta(self):
        labs = [{"lab_date": date(2026, 11, 18), "hb": 9.1, "k": None, "tsat": 18},
                {"lab_date": date(2026, 10, 18), "hb": 10.2, "k": 5.4},
                {"lab_date": date(2026, 11, 25), "hb": 7.0, "k": 6.5}]       # after `at` → ignored
        ctx = sc.snapshot(labs, [], self.at, dw=60, esa_dose="4000 IU")
        self.assertEqual(ctx["hb"], 9.1)
        self.assertEqual(ctx["hb_delta"], -1.1)
        self.assertEqual(ctx["k"], 5.4)           # falls back to the previous sheet when latest is null
        self.assertEqual(ctx["tsat"], 18)
        self.assertEqual(ctx["esa_iu"], 4000)
        self.assertEqual(ctx["dw"], 60)

    def test_sessions_idwg_gap_idh(self):
        ses = [{"date": date(2026, 11, 19), "pre": 63.0, "post": 60.4, "status": "completed", "idh": "idh"},
               {"date": date(2026, 11, 17), "pre": 62.6, "post": 60.1, "status": "completed", "idh": "no_idh"},
               {"date": date(2026, 11, 15), "pre": 62.0, "post": 60.0, "status": "completed", "idh": "no_idh"},
               {"date": date(2026, 11, 13), "pre": 70.0, "post": 68.0, "status": "cancelled", "idh": None}]
        ctx = sc.snapshot([], ses, self.at, dw=60.0)
        self.assertAlmostEqual(ctx["idwg_mean"], 2.53, places=2)
        self.assertAlmostEqual(ctx["post_gap"], 0.17, places=2)
        self.assertAlmostEqual(ctx["idh_rate"], 0.33, places=2)
        self.assertEqual(ctx["sessions_n"], 3)

    def test_esa_dose_parsing_and_med_class(self):
        self.assertEqual(sc.parse_esa_dose("40 mcg"), (40.0, "mcg"))
        self.assertEqual(sc.parse_esa_dose("งดชั่วคราว (เดิม 4000)"), (0.0, "IU"))
        self.assertEqual(sc.parse_esa_dose(None), (None, ""))
        self.assertEqual(sc.med_class("Sevelamer 800 mg"), "binder")
        self.assertEqual(sc.med_class("Eprex 4000 IU"), "esa")
        self.assertEqual(sc.med_class("Mystery drug", "analgesic"), "analgesic")


def _case(decision, when, **ctx):
    return {"source": f"esa:{when.toordinal()}{decision}", "hn": "1", "decision": decision, "decided_at": when, "context": ctx}


class MatcherTest(unittest.TestCase):
    def test_distance_needs_two_shared_features(self):
        self.assertIsNone(sc.distance({"hb": 9}, {"hb": 9}, "esa"))
        self.assertEqual(sc.distance({"hb": 9, "tsat": 20}, {"hb": 9, "tsat": 20}, "esa"), 0.0)
        self.assertGreater(sc.distance({"hb": 9, "tsat": 20}, {"hb": 13, "tsat": 20}, "esa"), 2.0)

    def test_predict_votes_nearest_and_explains(self):
        t = datetime(2026, 10, 1)
        cases = [_case("hold", t, hb=13.2, tsat=25) for _ in range(4)] + [_case("increase", t, hb=8.5, tsat=22) for _ in range(4)]
        for i, c in enumerate(cases):
            c["source"] = f"esa:{i}"
        p = sc.predict_from_cases({"hb": 13.0, "tsat": 24}, cases, "esa")
        self.assertEqual(p["predicted"], "hold")
        self.assertGreater(p["confidence"], 60)
        self.assertEqual(len(p["neighbors"]), sc.K_NEIGHBOURS)
        self.assertEqual(p["neighbors"][0]["decision"], "hold")
        self.assertIn("hold", p["votes"])
        p2 = sc.predict_from_cases({"hb": 8.0, "tsat": 20}, cases, "esa")
        self.assertEqual(p2["predicted"], "increase")

    def test_too_few_cases(self):
        p = sc.predict_from_cases({"hb": 9, "tsat": 20}, [_case("hold", datetime(2026, 1, 1), hb=9, tsat=20)], "esa")
        self.assertIsNone(p["predicted"])
        self.assertIn("ยังเรียนรู้ไม่พอ", p["reason"])

    def test_ctx_brief(self):
        b = sc._ctx_brief({"hb": 9.1, "tsat": 18, "esa_iu": 4000, "esa_text": "4000 IU", "idh_rate": 0.33}, "esa")
        self.assertIn("HB 9.1", b)
        self.assertIn("ESA 4000 IU", b)


# ───────────── fake DB for the pipeline ─────────────
class _Cur:
    def __init__(self, db):
        self.db = db
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        self.db.log.append((s, params))
        self._rows = []
        if s.startswith(("SAVEPOINT", "RELEASE", "ROLLBACK", "CREATE")):
            return
        if s.startswith("SELECT source FROM hd_clone_decisions"):
            self._rows = [(d["source"],) for d in self.db.decisions]
        elif s.startswith("SELECT source FROM hd_clone_predictions"):
            self._rows = [(p["source"],) for p in self.db.predictions]
        elif "FROM hd_esa_proposals WHERE status IN" in s:
            self._rows = [(r["id"], r["patient_id"], r["hn"], r["action"], r.get("proposed_dose"), r.get("current_dose"), r.get("hb"),
                           r["status"], r.get("decided_by"), r.get("decided_at"), r.get("note")) for r in self.db.esa if r["status"] != "pending"]
        elif "FROM hd_esa_proposals WHERE status = 'pending'" in s:
            self._rows = [(r["id"], r["patient_id"], r["hn"], r["action"], r.get("proposed_dose"), r.get("current_dose"), r.get("hb"))
                          for r in self.db.esa if r["status"] == "pending"]
        elif "FROM hd_dw_proposals" in s or "FROM hd_lab_proposals" in s or "FROM hd_shadow_findings" in s or "FROM hd_medication_orders" in s:
            self._rows = []
        elif s.startswith("SELECT id, hn, patient_name, dry_weight"):
            self._rows = [(1, "100", "นายทดสอบ", 60.0, "4000 IU", "AVF")]
        elif "FROM hd_labs" in s:
            self._rows = [(1, l["lab_date"], l.get("hb"), None, None, None, None, None, None, l.get("tsat"), None) for l in self.db.labs]
        elif "FROM hd_sessions s" in s:
            self._rows = []
        elif s.startswith("INSERT INTO hd_clone_decisions"):
            if not any(d["source"] == params[0] for d in self.db.decisions):
                self.db.decisions.append({"source": params[0], "patient_id": params[1], "hn": params[2], "domain": params[3], "decision": params[4],
                                          "physician": params[5], "decided_at": params[6], "detail": json.loads(params[7]), "context": json.loads(params[8])})
        elif s.startswith("INSERT INTO hd_clone_predictions"):
            if not any(p["source"] == params[0] for p in self.db.predictions):
                self.db.predictions.append({"id": len(self.db.predictions) + 1, "source": params[0], "domain": params[3], "predicted": params[4],
                                            "confidence": params[5], "n_cases": params[6], "neighbors": json.loads(params[7]), "actual": None, "matched": None})
        elif s.startswith("SELECT source, patient_id, hn, decision, physician, decided_at, context, detail FROM hd_clone_decisions"):
            dom = params[0]
            rows = [d for d in self.db.decisions if d["domain"] == dom]
            if "AND source <> %s" in s:
                rows = [d for d in rows if d["source"] != params[1]]
            self._rows = [(d["source"], d["patient_id"], d["hn"], d["decision"], d["physician"], d["decided_at"], d["context"], d["detail"]) for d in rows]
        elif s.startswith("SELECT p.id, p.predicted, d.decision, d.physician, d.decided_at FROM hd_clone_predictions p"):
            dec = {d["source"]: d for d in self.db.decisions}
            self._rows = [(p["id"], p["predicted"], dec[p["source"]]["decision"], dec[p["source"]]["physician"], dec[p["source"]]["decided_at"])
                          for p in self.db.predictions if p["actual"] is None and p["source"] in dec]
        elif s.startswith("UPDATE hd_clone_predictions SET actual"):
            for p in self.db.predictions:
                if p["id"] == params[-1]:
                    p["actual"], p["matched"] = params[0], params[1]
        else:
            self._rows = []

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    def __init__(self):
        self.log, self.decisions, self.predictions = [], [], []
        self.esa, self.labs = [], []

    def cursor(self):
        return _Cur(self)

    def commit(self):
        pass

    def rollback(self):
        pass


class PipelineTest(unittest.TestCase):
    def _db(self):
        db = _Conn()
        t0 = datetime(2026, 9, 1, 9, 0)
        # 6 past decisions: high Hb → hold (×3) · low Hb → increase (×3)
        for i in range(3):
            db.esa.append({"id": 10 + i, "patient_id": 1, "hn": "100", "action": "hold", "current_dose": "4000 IU", "hb": 13.3,
                           "status": "approved", "decided_by": "kamphon", "decided_at": t0 + timedelta(days=i * 20)})
            db.esa.append({"id": 20 + i, "patient_id": 1, "hn": "100", "action": "increase", "proposed_dose": "6000 IU", "current_dose": "4000 IU",
                           "hb": 8.4, "status": "approved", "decided_by": "kamphon", "decided_at": t0 + timedelta(days=10 + i * 20)})
        # labs: alternate so that the snapshot at each decision has the matching Hb
        for i in range(3):
            db.labs.append({"lab_date": (t0 + timedelta(days=i * 20 - 1)).date(), "hb": 13.3, "tsat": 25})
            db.labs.append({"lab_date": (t0 + timedelta(days=10 + i * 20 - 1)).date(), "hb": 8.4, "tsat": 22})
        return db

    def test_ingest_is_idempotent_and_snapshots_context(self):
        db = self._db()
        r1 = sc.ingest(db)
        self.assertEqual(r1["added"], 6)
        self.assertEqual(sc.ingest(db)["added"], 0)
        holds = [d for d in db.decisions if d["decision"] == "hold"]
        self.assertEqual(len(holds), 3)
        self.assertEqual(holds[0]["context"]["hb"], 13.3)
        incs = [d for d in db.decisions if d["decision"] == "increase"]
        self.assertEqual(incs[0]["context"]["hb"], 8.4)
        self.assertEqual(incs[0]["context"]["esa_iu"], 4000)

    def test_rejected_becomes_keep(self):
        db = self._db()
        db.esa.append({"id": 99, "patient_id": 1, "hn": "100", "action": "increase", "status": "rejected", "decided_by": "kamphon",
                       "decided_at": datetime(2026, 11, 1), "note": "รอ"})
        sc.ingest(db)
        self.assertEqual(next(d for d in db.decisions if d["source"] == "esa:99")["decision"], "keep")

    def test_shadow_mode_predict_then_reconcile(self):
        db = self._db()
        sc.ingest(db)
        # a new pending proposal with high Hb now → clone should predict "hold"
        db.labs.append({"lab_date": date(2026, 11, 27), "hb": 13.4, "tsat": 26})
        db.esa.append({"id": 50, "patient_id": 1, "hn": "100", "action": "hold", "current_dose": "4000 IU", "hb": 13.4, "status": "pending"})
        r = sc.predict_pending(db, min_cases=4, now=datetime(2026, 11, 28, 6, 0))
        self.assertEqual(r["made"], 1)
        p = db.predictions[0]
        self.assertEqual(p["source"], "esa:50")
        self.assertEqual(p["predicted"], "hold")
        self.assertTrue(p["neighbors"]["neighbors"])
        # second run makes nothing new
        self.assertEqual(sc.predict_pending(db, min_cases=4)["made"], 0)
        # physician decides → ledger gets it → reconcile marks matched
        db.esa[-1].update({"status": "approved", "decided_by": "kamphon", "decided_at": datetime(2026, 11, 28, 9, 0)})
        sc.ingest(db)
        self.assertEqual(sc.reconcile(db)["reconciled"], 1)
        self.assertEqual(p["actual"], "hold")
        self.assertTrue(p["matched"])

    def test_backtest_replays_in_time_order(self):
        db = self._db()
        sc.ingest(db)
        bt = sc.backtest(db, "esa", min_cases=3)
        self.assertEqual(bt["total_cases"], 6)
        self.assertGreaterEqual(bt["evaluated"], 2)
        self.assertIsNotNone(bt["agree_pct"])

    def test_run_cycle_shape(self):
        db = self._db()
        res = sc.run_cycle(db, min_cases=4)
        self.assertEqual(set(res), {"ingest", "reconcile", "predict"})

    def test_pattern_prompt_uses_cases_not_textbook(self):
        db = self._db()
        sc.ingest(db)
        seen = {}

        class R:
            status_code = 200
            text = "x"

            def json(self):
                return {"content": [{"type": "text", "text": "1. เมื่อ Hb > 13 ท่านงด ESA 3/3 ครั้ง"}]}

        def post(b):
            seen["body"] = json.loads(b)
            return R()
        res = sc.summarize_patterns(db, "esa", post_fn=post, model="m")
        self.assertIsNone(res["error"])
        self.assertEqual(res["n_cases"], 6)
        self.assertNotIn("temperature", seen["body"])
        self.assertIn("ตัดสิน: hold", seen["body"]["messages"][0]["content"])
        self.assertIn("ห้ามอ้างตำรา", seen["body"]["system"])
        self.assertTrue(any(q[0].startswith("INSERT INTO hd_clone_patterns") for q in db.log))


if __name__ == "__main__":
    unittest.main()
