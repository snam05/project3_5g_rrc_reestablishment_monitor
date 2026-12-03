"""Test web/server.py: API trên thư mục run tạm dựng từ fixture.

    python3 -m unittest discover -s tools/reest_oai/tests -v
"""

import json
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "web"))
import server  # noqa: E402


class TestWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="reest_web_"))
        shutil.copytree(HERE / "fixtures" / "success", cls.tmp / "20261202T140155Z-rlf-split")
        shutil.copytree(HERE / "fixtures" / "du_lost", cls.tmp / "20261202T140419Z-sc-du-lost")
        shutil.copytree(HERE / "fixtures" / "cell_change", cls.tmp / "20261202T120000Z-sc-cell-change")
        mono = cls.tmp / "20261129T010921Z-rlf"
        mono.mkdir()
        (mono / "gnb.log").write_text("x\n")
        cap = cls.tmp / "20261202T151303Z-rlf-split"  # lab.sh đang thu: chưa có until=, chưa có log
        cap.mkdir()
        (cap / "params.txt").write_text("mode=split scenario=fade seconds=2.0\n"
                                        "trigger=2026-12-02T15:13:05.9Z since=2026-12-02T15:12:55.9Z\n"
                                        "capture_pre=10 capture_post=5 capture_max=90 capture_idle=20 capture_wait=5\n")
        server.Handler.store = server.RunStore(cls.tmp)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as r:
            return r.status, r.headers["Content-Type"], r.read()

    def status(self, path):
        try:
            return self.get(path)[0]
        except urllib.error.HTTPError as e:
            return e.code

    def test_list_newest_first_with_outcomes(self):
        _, _, body = self.get("/api/runs")
        runs = json.loads(body)["runs"]
        self.assertEqual([r["name"] for r in runs][1:3], ["20261202T140419Z-sc-du-lost", "20261202T140155Z-rlf-split"])
        by = {r["name"]: r for r in runs}
        self.assertEqual(by["20261202T140155Z-rlf-split"]["sessions"][0]["outcome"], "SUCCESS")
        self.assertEqual(by["20261202T140419Z-sc-du-lost"]["sessions"][0]["outcome"], "FAILED")
        self.assertIn("monolithic", by["20261129T010921Z-rlf"]["error"])

    def test_capturing_run_is_not_an_error(self):
        _, _, body = self.get("/api/runs")
        r = {x["name"]: x for x in json.loads(body)["runs"]}["20261202T151303Z-rlf-split"]
        self.assertTrue(r["capturing"])
        self.assertIsNone(r["error"])
        self.assertEqual(r["sessions"], [])

    def test_run_detail_has_evidence_both_sides(self):
        _, _, body = self.get("/api/runs/20261202T140155Z-rlf-split")
        s = json.loads(body)["sessions"][0]
        self.assertEqual(len(s["messages"]), 58)
        self.assertEqual(len(s["steps"]), 21)
        self.assertEqual(s["case"], "same")
        self.assertEqual({st["case"] for st in s["steps"]}, {"", "fallback", "same", "other", "reest"})
        m25 = s["messages"][24]
        self.assertEqual({e["role"] for e in m25["evidence"]}, {"SEND", "RECV"})
        self.assertTrue(any(e["xer"] for e in m25["evidence"]))
        # bản tin xuống UE: chỉ có bằng chứng ở DU, kèm bản tin về
        m30 = s["messages"][29]
        self.assertEqual((m30["kind"], m30["iface"]), ("uu_dl", "Uu"))
        self.assertEqual({e["file"] for e in m30["evidence"]}, {"du.log"})
        self.assertEqual(m30["replies"][0]["id"], 32)
        files = {e["file"] for m in s["messages"] for e in m["evidence"]}
        self.assertNotIn("ue.log", files)
        self.assertNotIn("core.log", files)

    def test_cell_change_run(self):
        # Lab 2 DU: tóm tắt có cell_change, chi tiết có cell/DU và tên bản tin theo nhánh B, log du2.log mở được
        _, _, body = self.get("/api/runs")
        run = next(r for r in json.loads(body)["runs"] if r["name"] == "20261202T120000Z-sc-cell-change")
        self.assertEqual(run["sessions"][0]["cell_change"], "other_du")
        _, _, body = self.get("/api/runs/20261202T120000Z-sc-cell-change")
        s = json.loads(body)["sessions"][0]
        self.assertEqual((s["ctx"]["du_old"], s["ctx"]["du_new"]), ("du.log", "du2.log"))
        self.assertIn("khác cell, khác DU", s["ctx"]["cell_text"])
        m34 = s["messages"][37]
        self.assertIn("UEContextSetupRequest", m34["name"])
        ev = next(e for e in m34["evidence"] if e["role"] == "RECV")
        self.assertEqual(ev["file"], "du2.log")
        code, _, _ = self.get(f"/api/runs/20261202T120000Z-sc-cell-change/log?file=du2.log&line={ev['line']}")
        self.assertEqual(code, 200)

    def test_log_excerpt_highlights_block(self):
        _, _, body = self.get("/api/runs/20261202T140155Z-rlf-split")
        ev = next(e for e in json.loads(body)["sessions"][0]["messages"][24]["evidence"] if e["xer"])
        _, _, body = self.get(f"/api/runs/20261202T140155Z-rlf-split/log?file={ev['file']}&line={ev['line']}"
                              f"&end={ev['line_end']}")
        d = json.loads(body)
        nums = [l["n"] for l in d["lines"]]
        self.assertIn(ev["line"], nums)
        self.assertIn(ev["line_end"], nums)
        self.assertFalse(any(l["text"].startswith("rfsim5g") for l in d["lines"]))

    def test_rejects_paths_outside_runs(self):
        self.assertEqual(self.status("/api/runs/..%2F..%2Fetc"), 404)
        self.assertEqual(self.status("/api/runs/20261202T140155Z-rlf-split/log?file=../../x&line=1"), 404)
        self.assertEqual(self.status("/api/runs/20261202T140155Z-rlf-split/log?file=params.txt&line=1"), 404)
        # tool chỉ dùng log gNB: web không mở log UE hay AMF
        self.assertEqual(self.status("/api/runs/20261202T140155Z-rlf-split/log?file=ue.log&line=1"), 404)
        self.assertEqual(self.status("/api/runs/20261202T140155Z-rlf-split/log?file=core.log&line=1"), 404)
        self.assertEqual(self.status("/static/..%2Fserver.py"), 404)

    def test_static_page(self):
        code, ctype, body = self.get("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn(b"/static/app.js", body)


if __name__ == "__main__":
    unittest.main()
