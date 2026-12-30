"""Đối chiếu log gNB thật đã cắt với các mốc UE kiểm soát được. Không cần Docker."""

import contextlib
import io
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import reest_oai as ro
import validation_report as report
from ue_validator import read_ue
from web.server import RunStore

LAB = HERE.parents[2] / "lab" / "lab.sh"
SUCCESS = """ue | 2026-12-02T16:17:10.000000Z 10284.000000 [NR_RRC] A [UE 0] RNTI 0x9fc0 Initiating RRC re-establishment (cause=otherFailure)
10286.800000 [PHY] A Initial sync successful, PCI: 1
10286.900000 [NR_RRC] D RRCReestablishmentRequest Encoded
10286.950000 [NR_MAC] A RA-Msg3 transmitted
10286.980000 [NR_RRC] I RNTI 0xeb66 Received RRCReestablishment
10286.981000 [NR_RRC] I RNTI 0xeb66 Generating RRCReestablishmentComplete
10287.401000 [PDCP] I DRB 1 re-established
10287.410000 [NR_RRC] I RNTI 0xeb66 Generating RRCReconfigurationComplete
"""
FALLBACK = """10500.000000 [NR_RRC] A RNTI 0x8ab7 Initiating RRC re-establishment
10506.300000 [NR_RRC] D RRCReestablishmentRequest Encoded
10506.390000 [NR_RRC] W RNTI 0x74a8 Received RRCSetup in response to RRCReestablishment request
10506.400000 [NR_RRC] I RNTI 0x74a8 Generating RRCSetupComplete
10506.800000 [NR_RRC] I RNTI 0x74a8 Generating RRCReconfigurationComplete
"""


class TestValidation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def fixture(self, name="same_cell", ue=SUCCESS):
        d = shutil.copytree(HERE / "fixtures" / name, self.root / name)
        if ue is not None:
            (d / "ue.log").write_text(ue)
        return d

    def test_fresh_analysis_ignores_old_reports_and_writes_nothing(self):
        d = self.fixture()
        (d / "params.txt").write_text("stop=final last_check=sessions=1,final=1,outcomes=FAILED")
        (d / "summary.txt").write_text("FAILED #25")
        snapshot = lambda: {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in d.iterdir()}
        before = snapshot()
        result = report.validate_run(d)
        self.assertEqual(result.rows[0].verdict, "MATCH")
        self.assertEqual(result.paired, 1)
        self.assertEqual(snapshot(), before)
        (d / "ue.log").write_text(SUCCESS.replace("eb66", "ffff"))
        r, = report.validate_run(d).rows
        self.assertEqual((r.gnb, r.verdict), ("SUCCESS", "MISMATCH"))

    def test_bad_time_pci_rnti_drb_and_cause(self):
        d = self.fixture()
        for old, new in (("10287.410000", "10288.000000"), ("PCI: 1", "PCI: 0"),
                         ("9fc0", "0abc"), ("DRB 1", "DRB 2"), ("otherFailure", "handoverFailure")):
            with self.subTest(old=old):
                (d / "ue.log").write_text(SUCCESS.replace(old, new))
                self.assertEqual(report.validate_run(d).rows[0].verdict, "MISMATCH")

    def test_incomplete_attempt_not_rescued_by_fresh_setup(self):
        ue = SUCCESS.split("10287.401000")[0] + """10287.400000 [NR_RRC] I Generation of RRCSetupRequest
10287.410000 [NR_RRC] I RNTI 0xeb66 Generating RRCReconfigurationComplete
"""
        r, = report.validate_run(self.fixture(ue=ue)).rows
        self.assertEqual(r.verdict, "INCONCLUSIVE")

    def test_fallback_explicit_response(self):
        d = self.fixture("fallback", FALLBACK)
        r, = report.validate_run(d).rows
        self.assertEqual((r.verdict, r.ue), ("MATCH", "SETUP_GENERATED"))
        (d / "ue.log").write_text(FALLBACK.replace("Received RRCSetup in response to RRCReestablishment request",
                                                   "Received RRCReestablishment"))
        self.assertEqual(report.validate_run(d).rows[0].verdict, "MISMATCH")

    def test_two_sessions_and_unmatched_ue(self):
        d = self.fixture()
        for path in (HERE / "fixtures" / "cell_change").glob("*.log"):
            with (d / path.name).open("a") as file:
                file.write("\n" + path.read_text())
        with (d / "ue.log").open("a") as ue:
            ue.write("""10383.000000 [NR_RRC] A RNTI 0xeb66 Initiating RRC re-establishment
10385.800000 [PHY] A Initial sync successful, PCI: 0
10385.910000 [NR_RRC] I RNTI 0xdcf4 Received RRCReestablishment
10385.915000 [NR_RRC] I RNTI 0xdcf4 Generating RRCReestablishmentComplete
10386.200000 [PDCP] I DRB 1 re-established
10386.210000 [NR_RRC] I RNTI 0xdcf4 Generating RRCReconfigurationComplete
10387.900000 [NR_RRC] A RNTI 0xdcf4 Initiating RRC re-establishment
10388.000000 [NR_RRC] I RNTI 0x0abc Received RRCReestablishment
""")
        run = report.validate_run(d)
        self.assertEqual((run.paired, run.attempts), (2, 3))
        self.assertEqual([r.verdict for r in run.rows], ["MATCH", "MATCH", "REVIEW"])

    def test_t311_before_request(self):
        ue = """1220.445489 [NR_RRC] A RNTI 0x7635 Initiating RRC re-establishment
1228.298958 [NR_RRC] W RNTI 0x7635 Timer T311 expired!
1230.386971 [NR_RRC] D RNTI 0x0000 Generation of RRCSetupRequest
"""
        d = self.fixture("no_reest", ue)
        r, = report.validate_run(d).rows
        self.assertEqual((r.ue, r.verdict), ("T311_EXPIRED", "MATCH"))

    def test_rach_retry_before_msg3_does_not_steal_request(self):
        retry = """10282.000000 [NR_RRC] A RNTI 0x9fc0 Initiating RRC re-establishment
10282.010000 [NR_RRC] D RRCReestablishmentRequest Encoded
10282.200000 [MAC] W Response window timer expired, RAR reception failed
10282.300000 [NR_RRC] D RNTI 0x9fc0 Received NR_RRC_MAC_RA_IND: RA failed
"""
        d = self.fixture(ue=retry + SUCCESS)
        run = report.validate_run(d)
        self.assertEqual((run.attempts, run.requests, run.paired), (2, 1, 1))
        self.assertEqual([(r.ue, r.verdict) for r in run.rows],
                         [("CFG_GENERATED", "MATCH"), ("RA_FAILED_NO_MSG3", "PARTIAL")])
        for old, new, expected in (("RA failed", "other", "INCONCLUSIVE"),
                                   ("RNTI 0x9fc0 Received", "RNTI 0x9fc1 Received", "INCONCLUSIVE"),
                                   ("RAR reception failed", "other", "INCONCLUSIVE"),
                                   ("10282.300000", "10282.250000 [NR_MAC] A RA-Msg3 transmitted\n10282.300000",
                                    "PEER_DIFFERENCE")):
            with self.subTest(old=old):
                (d / "ue.log").write_text(retry.replace(old, new) + SUCCESS)
                self.assertEqual(report.validate_run(d).rows[-1].verdict, expected)

    def test_t301_contradicts_success(self):
        d = self.fixture(ue=SUCCESS.split("10286.980000")[0] +
                         "10287.300000 [NR_RRC] W RNTI 0xeb66 Timer T301 expired!\n")
        r, = report.validate_run(d).rows
        self.assertEqual((r.ue, r.verdict), ("T301_EXPIRED", "MISMATCH"))

    def test_ul_failure_after_response_is_not_another_attempt(self):
        d = self.fixture()
        with (d / "du2.log").open("a") as du:
            du.write("\n10288.000000 [NR_MAC] W UE eb66: Detected UL Failure on PUSCH after 10 PUSCH DTX\n"
                     "10305.000000 [NR_MAC] I UE eb66 out-of-sync\n")
        state = "10304.100000 [NR_RRC] D RNTI 0xeb66 RRC Status 2\n"
        (d / "ue.log").write_text(SUCCESS + state)
        run = report.validate_run(d)
        self.assertEqual((run.attempts, run.requests, run.paired), (1, 1, 1))
        self.assertEqual([(r.ue, r.verdict) for r in run.rows], [("CFG_GENERATED", "MATCH"),
                                                                ("NO_NEW_ATTEMPT", "PARTIAL")])
        for other in (state.replace("eb66", "ee66"), state.replace("10304", "10289"),
                      "10289.000000 [NR_RRC] I RNTI 0xeb66 RRC moved into IDLE state\n" + state):
            (d / "ue.log").write_text(SUCCESS + other)
            self.assertEqual(report.validate_run(d).rows[-1].verdict, "INCONCLUSIVE")

    def test_idle_and_fresh_setup_after_ul_failure(self):
        ue = """1218.100000 [NR_RRC] D RRC Status 2
1221.100000 [NR_RRC] I RNTI 0x7635 RRC moved into IDLE state
1230.386971 [NR_RRC] D RNTI 0x0000 Generation of RRCSetupRequest
"""
        d = self.fixture("no_reest", ue)
        r, = report.validate_run(d).rows
        self.assertEqual((r.ue, r.verdict), ("IDLE_THEN_SETUP", "MATCH"))
        self.assertFalse(r.paired)
        for old, new in (("7635", "aaaa"), ("Generation of", "no"), ("1230.386971", "1231.386971"),
                         ("1221.100000", "1217.000000"), ("1218.100000", "1220.000000")):
            with self.subTest(old=old):
                (d / "ue.log").write_text(ue.replace(old, new))
                self.assertEqual(report.validate_run(d).rows[0].verdict, "INCONCLUSIVE")

    def test_receipt_after_parser_halt_vs_peer_difference(self):
        d = self.fixture()
        du = d / "du2.log"
        du.write_text(du.read_text().replace("UE eb66: Received Ack of Msg4", "no ACK"))
        r, = report.validate_run(d).rows
        self.assertEqual((r.gnb, r.verdict), ("FAILED #30", "REVIEW"))
        cp = d / "cucp.log"
        cp.write_text(cp.read_text().replace("Received RRCRe", "missing"))
        self.assertEqual(report.validate_run(d).rows[0].verdict, "PEER_DIFFERENCE")

    def test_rrc_confirmed_keeps_issue_and_checks_ue(self):
        d = self.fixture()
        du = d / "du2.log"
        du.write_text("".join(line for line in du.read_text().splitlines(True) if not re.search(r"\[GTPU\]\s+D ", line)))
        run = report.validate_run(d)
        self.assertEqual((run.status, run.rows[0].verdict), ("RRC_CONFIRMED", "PARTIAL"))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            report.print_run(run, verbose=False, issues=True)
        self.assertIn("RRC_CONFIRMED #57", stdout.getvalue())
        (d / "ue.log").write_text(SUCCESS.replace("eb66", "aaaa"))
        self.assertEqual(report.validate_run(d).rows[0].verdict, "MISMATCH")
        self.assertEqual(RunStore(self.root, {}).get(d.name)["status"], "RRC_CONFIRMED")

    def test_abort_missing_ue_and_empty_ue(self):
        d = self.fixture(ue=None)
        self.assertEqual(report.validate_run(d).status, "MISSING_LOG")
        (d / "ue.log").write_text("no timestamp")
        self.assertEqual(report.validate_run(d).rows[0].verdict, "INCONCLUSIVE")
        (d / "params.txt").write_text("stop=aborted trigger=test")
        (d / "ue.log").write_text(SUCCESS)
        run = report.validate_run(d)
        self.assertEqual((run.status, run.rows[0].verdict), ("ABORTED", "INCONCLUSIVE"))

    def test_ra_does_not_count_as_reestablishment(self):
        d = self.fixture("no_reest", "1221.001000 [NR_RRC] D RNTI 0x7635 Received NR_RRC_MAC_RA_IND: RA successful\n"
                         "1221.010000 [NR_RRC] I RNTI 0x7635 Generating RRCReconfigurationComplete\n")
        (d / "du.log").write_text("1219.673324 [NR_MAC] W UE 7635: Detected UL Failure on PUSCH after 10 PUSCH DTX\n"
                                  "1221.000000 [NR_MAC] A RA with C-RNTI 7635 complete\n")
        self.assertFalse(read_ue(d / "ue.log").attempts)
        r, = report.validate_run(d).rows
        self.assertEqual((r.gnb, r.verdict), ("UL_SELF_RECOVERY", "MATCH"))

    def test_terminal_all_issues_and_one_run(self):
        self.fixture()
        self.fixture("fallback", FALLBACK.replace("0x74a8", "0x0001"))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(report.main(["--runs", str(self.root), "--issues"]), 1)
        self.assertIn("[MISMATCH]", stdout.getvalue())
        self.assertNotIn("[MATCH]", stdout.getvalue())
        self.assertIn("Đã quét 2 lượt", stdout.getvalue())
        proc = subprocess.run([str(LAB), "validate", "--runs", str(self.root), "same_cell"],
                              capture_output=True, text=True, check=True)
        self.assertIn("ue.log:1", proc.stdout)
        self.assertIn("cucp.log:", proc.stdout)
        self.assertNotIn("fallback", proc.stdout)

    def test_web_starts_fresh_without_validation(self):
        d = self.fixture()
        (d / "params.txt").write_text("stop=final last_check=sessions=1,final=1,outcomes=FAILED")
        (d / "summary.txt").write_text("FAILED #25")
        with patch.object(report, "read_ue", side_effect=AssertionError("Web không đọc UE")):
            first = RunStore(self.root, {})
            first.preload()
            result = first.get(d.name)
            (d / "summary.txt").write_text("INVALID")
            (d / "ue.log").write_text("")
            self.assertIs(first.get(d.name), result)
            self.assertEqual(result["sessions"][0]["outcome"], "SUCCESS")
            self.assertNotIn("summary.txt", result["extra"])
            self.assertNotIn("last_check", str(result["extra"]))
            self.assertNotIn("outcomes", result["params"])
            self.assertNotIn("ue.log", result["files"])
            with patch.object(ro.ReestablishmentFlowAnalyzer, "run_analysis",
                              side_effect=ValueError("new parser")) as parser:
                fresh = RunStore(self.root, {})
                fresh.preload()
                parser.assert_called_once()
                self.assertIn("new parser", fresh.get(d.name)["error"])
