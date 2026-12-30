import json
import os
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import sys
sys.path.insert(0, str(ROOT))

from app.engine import load_rules, review_document
from app.eval import run_eval
from app import store


class EngineTests(unittest.TestCase):
    def test_golden_set(self):
        report = run_eval(verbose=False)
        self.assertEqual(report["cases_passed"], report["cases"])
        self.assertEqual(report["assertions_passed"], report["assertions_total"])
        self.assertEqual(report["rule_f1"], 1.0)

    def test_pass_has_no_findings(self):
        rules = load_rules()
        raw = (ROOT / "samples/pass-01-运维检修用房新建项目.md").read_text(encoding="utf-8")
        out = review_document(raw, rules)
        self.assertEqual(out["verdict"], "green")
        self.assertEqual(out["findings"], [])
        self.assertEqual(out["summary"]["checks_passed"], 12)

    def test_fail_has_evidence(self):
        rules = load_rules()
        raw = (ROOT / "samples/fail-01-投资估算不平且资金待定.md").read_text(encoding="utf-8")
        out = review_document(raw, rules)
        self.assertEqual(out["verdict"], "red")
        for f in out["findings"]:
            if f["rule_id"] not in ("R01", "R02", "R09"):
                self.assertTrue(f["evidence"], f["rule_id"])


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["PR_REVIEW_DB"] = str(Path(self.tmp.name) / "test.db")
        store.init_db()

    def tearDown(self):
        os.environ.pop("PR_REVIEW_DB", None)
        self.tmp.cleanup()

    def test_review_action_finalize_export(self):
        rules = load_rules()
        raw = (ROOT / "samples/fail-01-投资估算不平且资金待定.md").read_text(encoding="utf-8")
        result = review_document(raw, rules)
        rid = store.create_review("fail-01", result["title"], raw, result)
        review = store.get_review(rid)
        self.assertEqual(review["status"], "pending")
        self.assertFalse(review["progress"]["can_finalize"])
        reds = [f for f in review["findings"] if f["severity"] == "red"]
        for f in reds[:-1]:
            store.act_finding(f["id"], "accept", "按要求补正")
        with self.assertRaises(ValueError):
            store.finalize_review(rid, "王复核")
        store.act_finding(reds[-1]["id"], "override", "已补充材料，复核改判")
        review = store.get_review(rid)
        self.assertTrue(review["progress"]["can_finalize"])
        out = store.finalize_review(rid, "王复核")
        self.assertEqual(out["status"], "finalized")
        self.assertIn("预审证据包", out["markdown"])
        self.assertIn("王复核", out["markdown"])
        self.assertIn("审计轨迹", out["markdown"])
        audit = store.get_audit(100)
        actions = [a["action"] for a in audit]
        self.assertIn("run_review", actions)
        self.assertIn("review_finding", actions)
        self.assertIn("finalize", actions)

    def test_override_requires_note(self):
        rules = load_rules()
        raw = (ROOT / "samples/fail-01-投资估算不平且资金待定.md").read_text(encoding="utf-8")
        result = review_document(raw, rules)
        rid = store.create_review("fail-01", result["title"], raw, result)
        fid = store.get_review(rid)["findings"][0]["id"]
        with self.assertRaises(ValueError):
            store.act_finding(fid, "override", "")


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["PR_REVIEW_DB"] = str(Path(self.tmp.name) / "api.db")
        store.init_db()
        from app.server import Handler
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        os.environ.pop("PR_REVIEW_DB", None)
        self.tmp.cleanup()

    def _req(self, path, method="GET", data=None, raw=False):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method)
        body = None
        if data is not None:
            body = json.dumps(data).encode("utf-8")
            req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, data=body, timeout=10) as resp:
            content = resp.read().decode("utf-8")
            return content if raw else json.loads(content)

    def test_closed_loop_http(self):
        html = self._req("/", raw=True)
        self.assertIn("项目建议书预审智能体", html)
        samples = self._req("/api/samples")
        self.assertEqual(len(samples["items"]), 8)
        sid = next(x["id"] for x in samples["items"] if x["tone"] == "fail")
        review = self._req("/api/reviews", "POST", {"sample_id": sid})
        self.assertEqual(review["result"]["verdict"], "red")
        self.assertFalse(review["progress"]["can_finalize"])
        reds = [f for f in review["findings"] if f["severity"] == "red"]
        for f in reds:
            review = self._req(f"/api/findings/{f['id']}/action", "POST", {"action": "accept", "note": "补正后复核", "actor": "李复核"})
        self.assertTrue(review["progress"]["can_finalize"])
        review = self._req(f"/api/reviews/{review['id']}/finalize", "POST", {"reviewer": "李复核"})
        self.assertEqual(review["status"], "finalized")
        self.assertIn("预审证据包", review["export_markdown"])
        md = self._req(f"/api/reviews/{review['id']}/export", raw=True)
        self.assertIn("规则命中与人工复核记录", md)


if __name__ == "__main__":
    unittest.main()
