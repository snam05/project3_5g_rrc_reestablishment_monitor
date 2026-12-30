"""Hồi quy ghép bản tin, chất lượng lượt thu và thống kê. Không cần Docker."""

import contextlib
import copy
import csv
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
import statistics_report as stats
from run_info import cpu_set, parse_params, ping_stats, run_status

FIX = HERE / "fixtures" / "same_cell"
LAB = HERE.parents[2] / "lab" / "lab.sh"


class TestMatching(unittest.TestCase):
    def setUp(self):
        self.load_fixture()

    def load_fixture(self):
        self.az = ro.ReestablishmentFlowAnalyzer({k: str(FIX / v) for k, v in ro.LOG_FILES.items()})
        self.az.load_logs()
        self.du = self.az.records[ro.Source.DU2]
        self.cp = self.az.records[ro.Source.CUCP]
        self.up = self.az.records[ro.Source.CUUP]

    def evaluate(self):
        self.az.discover_sessions()
        s, = self.az.sessions
        ro.evaluate_session(s)
        return s

    def remove_du_xer(self):
        for r in self.du:
            r.xer_kind = None
            r.xer_lines = []

    def test_rrc_receipts_without_du_xer(self):
        self.remove_du_xer()
        s = self.evaluate()
        self.assertEqual(run_status({}, self.az), "RRC_CONFIRMED")
        self.assertEqual(s.r(25).status, ro.FlowStatus.INCOMPLETE)
        self.assertFalse(s.r(25).ev("RECV"))
        self.assertEqual(s.ctx.t("t_rrc"), 10287.318483)
        self.assertEqual(s.ctx.t("t_cfg"), 10287.454137)
        self.assertIsNone(s.ctx.t("t_drb"))
        self.assertFalse(s.is_overall_success)

    def test_no_xer_wrong_ue_or_transaction(self):
        for old, new in (("UE ID 1", "UE ID 2"), ("eb66", "eb67"), ("5397fb1", "5397fb2"),
                         ("xid 3", "xid 2"), ("after re-establishment", "unrelated")):
            with self.subTest(old=old):
                self.load_fixture()
                self.remove_du_xer()
                for r in self.cp:
                    if "Generate RRCReconfiguration after" in r.msg:
                        r.msg = r.msg.replace(old, new)
                s = self.evaluate()
                self.assertNotEqual(s.outcome, ro.Outcome.RRC_CONFIRMED)
                self.assertIsNone(s.ctx.t("t_cfg"))

    def test_no_xer_next_request_limits_receipts(self):
        self.remove_du_xer()
        self.az.discover_sessions()
        s, = self.az.sessions
        s.t_end = 10287.4
        ro.evaluate_session(s)
        self.assertIsNone(s.ctx.t("t_cfg"))
        self.assertNotEqual(s.outcome, ro.Outcome.RRC_CONFIRMED)

    def test_no_xer_transaction_rejected_after_received(self):
        self.remove_du_xer()
        bad = copy.copy(next(r for r in self.cp if "Received RRCReconfigurationComplete" in r.msg))
        bad.mono += 0.01
        bad.msg = "UE 1: Received RRC Reconfiguration Complete with xid 3 while no transaction is ongoing"
        self.cp.append(bad)
        s = self.evaluate()
        self.assertNotEqual(s.outcome, ro.Outcome.RRC_CONFIRMED)
        self.assertIsNone(s.ctx.t("t_cfg"))

    def test_cuup_receipt_without_du_gtpu_debug(self):
        self.du[:] = [r for r in self.du if not re.search(r"\[GTPU\]\s+D ", r.raw)]
        s = self.evaluate()
        self.assertEqual(s.outcome, ro.Outcome.RRC_CONFIRMED)
        self.assertIs(s.blocked_at, s.r(57))
        self.assertFalse(s.r(57).ev("SEND"))
        self.assertEqual(s.ctx.t("t_drb_rx"), s.rt(57, "RECV"))
        self.assertGreaterEqual(s.ctx.t("t_drb"), s.ctx.t("t_drb_rx"))
        self.assertFalse(s.is_overall_success)

    def test_missing_cuup_receipt_not_rescued_by_pdcp(self):
        self.du[:] = [r for r in self.du if not re.search(r"\[GTPU\]\s+D ", r.raw)]
        self.up[:] = [r for r in self.up if "bytes packet for: TEID" not in r.msg]
        s = self.evaluate()
        self.assertIs(s.blocked_at, s.r(57))
        self.assertNotEqual(s.outcome, ro.Outcome.RRC_CONFIRMED)
        self.assertIsNone(s.ctx.t("t_drb"))

    def test_gtpu_debug_enabled_but_send_missing(self):
        self.du[:] = [r for r in self.du if "sending a packet to UE:RAB:TEID" not in r.msg]
        s = self.evaluate()
        self.assertIs(s.blocked_at, s.r(57))
        self.assertNotEqual(s.outcome, ro.Outcome.RRC_CONFIRMED)
        self.assertIsNone(s.ctx.t("t_drb"))

    def test_measurement_first(self):
        # Đảo thứ tự 2 SDU và hai bản F1AP, cách nhau dưới 3 ms.
        for r in self.du:
            if r.line in (968, 971, 972):
                r.mono -= .001
        for r in self.cp:
            if 1994 <= r.line <= 2043:
                r.mono -= .001
        s = self.evaluate()
        self.assertEqual(s.outcome, ro.Outcome.SUCCESS)
        self.assertEqual(s.r(50).details["sdu_size"], 8)
        self.assertEqual([e.rec.line for e in s.r(51).ev("SEND")], [969, 970])
        self.assertEqual(s.r(52).ev("SEND")[0].rec.line, 1993)

    def test_measurement_alone_not_complete(self):
        self.du[:] = [r for r in self.du if r.line != 965]
        s = self.evaluate()
        self.assertIs(s.blocked_at, s.r(50))
        self.assertIsNone(s.ctx.t("t_cfg"))

    def test_f1_container_contradicts_sdu_size(self):
        for r in self.cp:
            if 1947 <= r.line < 1993:
                r.xer_lines = [x.replace("<RRCContainer>", "<RRCContainer>00 ") for x in r.xer_lines]
        s = self.evaluate()
        self.assertIs(s.blocked_at, s.r(51))
        self.assertIsNone(s.ctx.t("t_cfg"))

    def test_pdcp_line_between_decode_and_xer(self):
        decode = next(r for r in self.cp if r.line == 2046)
        pdcp = copy.copy(next(r for r in self.cp if r.line == 2044))
        pdcp.mono = decode.mono + 1e-6
        pdcp.xer_lines, decode.xer_lines = decode.xer_lines, []
        self.cp.append(pdcp)
        self.assertEqual(self.evaluate().r(52).details["xid"], 3)

    def test_wrong_xid_does_not_produce_cfg_metric(self):
        for r in self.cp:
            if r.line == 2046:
                r.xer_lines = [x.replace("Identifier>3<", "Identifier>1<") for x in r.xer_lines]
        s = self.evaluate()
        self.assertIs(s.blocked_at, s.r(52))
        self.assertIsNone(s.ctx.t("t_cfg"))

    def delay_e1(self):
        for r in self.up:
            if r.mono > 10287.3234:
                r.mono += 2
        for r in self.cp:
            if 1888 <= r.line <= 1946:
                r.mono += 2

    def test_late_e1(self):
        self.delay_e1()
        s = self.evaluate()
        self.assertEqual(s.outcome, ro.Outcome.E1_LATE)
        self.assertGreater(s.r(45).details["late_ms"], 2000)
        self.assertIsNotNone(s.ctx.t("t_cfg"))
        self.assertIsNone(s.ctx.t("t_drb"))

    def test_other_pdu_session_is_not_late_e1(self):
        self.delay_e1()
        for r in self.up:
            r.msg = r.msg.replace("updating PDU session ID 1", "updating PDU session ID 2")
        s = self.evaluate()
        self.assertIs(s.blocked_at, s.r(45))
        self.assertNotIn("late_ms", s.r(45).details)
        self.assertIsNotNone(s.ctx.t("t_cfg"))
        self.assertIsNone(s.ctx.t("t_drb"))

    def test_ambiguous_late_e1(self):
        self.delay_e1()
        other = copy.copy(next(r for r in self.up if "updating PDU session ID" in r.msg))
        other.mono += .05
        self.up.append(other)
        s = self.evaluate()
        self.assertIs(s.blocked_at, s.r(45))
        self.assertNotIn("late_ms", s.r(45).details)

    def test_wrong_drb(self):
        for r in self.up:
            r.msg = r.msg.replace("deliver_sdu_drb() (drb 1)", "deliver_sdu_drb() (drb 2)")
        s = self.evaluate()
        self.assertIs(s.blocked_at, s.r(58))
        self.assertIsNone(s.ctx.t("t_drb"))

    def test_tool_error_is_not_network_failure(self):
        with patch.object(ro, "check_gnb_errors", side_effect=ValueError("test")):
            s = self.evaluate()
        self.assertEqual(s.outcome, ro.Outcome.ANALYSIS_ERROR)
        self.assertIn("final=0", ro.capture_status(self.az))

    def test_interleaved_xer(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cucp.log"
            path.write_text("""1.000000 [NR_RRC] D RRC
<DL-DCCH-Message>
1.000001 [E1AP] E ASN1 ENCODER PRINT START
<E1AP-PDU>
</DL-DCCH-Message>
</E1AP-PDU>
1.000002 [E1AP] E ASN1 ENCODER PRINT END
1.000003 [NR_RRC] D DCCH
<UL-DCCH-Message>
<rrc-TransactionIdentifier>3</rrc-TransactionIdentifier>
</UL-DCCH-Message>
""")
            (dl, e1, ul), _ = ro.parse_log_file(str(path), ro.Source.CUCP)
        self.assertEqual(dl.xer_lines[-1], "</DL-DCCH-Message>")
        self.assertEqual(e1.xer_lines, ["<E1AP-PDU>", "</E1AP-PDU>"])
        self.assertEqual(ul.xers[0].xid, 3)

    def test_self_recovery_requires_same_du(self):
        failure = next(r for r in self.du if "Detected UL Failure" in r.msg)
        ra = next(r for r in self.du if "RA with C-RNTI" in r.msg and "complete" in r.msg)
        ra.msg = "RA with C-RNTI 9fc0 complete"
        for src, n in [(ro.Source.DU, 0), (ro.Source.DU2, 1)]:
            az = ro.ReestablishmentFlowAnalyzer({})
            ra.source = src
            az.records[ro.Source.DU2] = [failure]
            az.records.setdefault(src, []).append(ra)
            az.discover_sessions()
            self.assertEqual(az.self_recoveries, n)
            self.assertEqual(len(az.sessions), 1 - n)


class TestRunInfo(unittest.TestCase):
    params = dict(trigger="1970-01-01T00:00:10.000Z", until="1970-01-01T00:00:14.000Z")
    pre = "[9.500] 64 bytes from host: icmp_seq=1\n[9.750] 64 bytes from host: icmp_seq=2\n"

    def test_ping_trailing_loss_and_recovery(self):
        text = self.pre + "18 packets transmitted, 2 received, 88.9% packet loss"
        data = ping_stats(text, self.params)
        self.assertEqual(data["max_gap_ms"], 250)
        self.assertEqual(data["trailing_unanswered"], 16)
        self.assertEqual(data["trailing_outage_ms"], 4250)
        self.assertIs(data["ping_recovered"], False)
        text = self.pre + "[13.750] 64 bytes from host: icmp_seq=18\n19 packets transmitted, 3 received, 84% packet loss"
        self.assertIs(ping_stats(text, self.params)["ping_recovered"], True)
        self.assertIsNone(ping_stats(self.pre, self.params)["ping_recovered"])

    def test_run_status_and_cpu(self):
        self.assertEqual(run_status({"stop": "aborted"}), "ABORTED")
        self.assertEqual(cpu_set(parse_params("OAI_LAB_CPUSET=1-4 cpuset_oai_du=2-3")), ("2-3", "docker"))

    def test_outliers_need_comparable_measurements(self):
        rows = [dict(cfg_recovery_ms=v, loss_db=30) for v in (1, 2, 3, 4, 100)]
        rows.append(dict(cfg_recovery_ms=101, loss_db=65))
        stats.mark_outliers(rows)
        self.assertIs(rows[4]["cfg_recovery_ms_outlier"], True)
        self.assertNotIn("cfg_recovery_ms_outlier", rows[-1])

    def test_export_keeps_excluded_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            for n, stop in enumerate(("final", "aborted")):
                d = shutil.copytree(FIX, Path(tmp) / str(n))
                (d / "params.txt").write_text(f"kind=rlf name=rlf trigger=start stop={stop} until=end "
                                              "last_check=sessions=1,final=1,outcomes=FAILED")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                stats.main(["--runs", tmp, "--export", "csv"])
            valid, aborted = csv.DictReader(io.StringIO(buf.getvalue()))
            self.assertEqual(valid["included"], "True")
            self.assertEqual(valid["outcome"], "SUCCESS")
            self.assertNotIn("last_check", valid)
            self.assertTrue(valid["msg_58_from_req_ms"])
            self.assertEqual(aborted["included"], "False")
            self.assertEqual(aborted["run_status"], "ABORTED")
            self.assertEqual(aborted["outcome"], "SUCCESS")


@unittest.skipUnless(shutil.which("bash") and shutil.which("bc"), "cần bash và bc")
class TestCapture(unittest.TestCase):
    def test_du_lost_waits_for_first_start(self):
        script = r'''
source "$1" help >/dev/null
timeout() {
    if [ "$2" != docker ] || [ "$3" != logs ]; then return 1; fi
    echo "2026-12-29T10:00:00Z RNTI 0x0321 Initiating RRC re-establishment"
    echo "2026-12-29T10:00:01Z RNTI 0xf58c Initiating RRC re-establishment"
}
dc() { return 1; }
wait_ue_reestab_start start 30 --during-fade
'''
        proc = subprocess.run(["bash", "-c", script, "test", str(LAB)], capture_output=True, text=True,
                              check=True, timeout=5)
        self.assertEqual(proc.stdout.strip(), "0321")

    def test_du_lost_only_releases_current_rnti_during_fade(self):
        with patch.object(sys, "path", [str(LAB.parent), *sys.path]):
            import fade
        for reply, now, allowed in (("single UE RNTI 0321", 5, True),
                                    ("single UE RNTI 0321", 10, False),
                                    ("single UE RNTI f58c", 5, False),
                                    ("different number of UEs", 5, False)):
            with self.subTest(reply=reply, now=now), patch.object(fade, "command", return_value=reply) as cmd, \
                    patch.object(fade, "virtual_time", return_value=(now, 1)), contextlib.redirect_stdout(io.StringIO()):
                conn = object()
                if allowed:
                    fade.release_current_ue(conn, "0321", 10)
                    self.assertEqual(cmd.call_args_list[-1].args, (conn, "ci force_ue_release 0321"))
                else:
                    with self.assertRaises(SystemExit):
                        fade.release_current_ue(conn, "0321", 10)
                    cmd.assert_called_once_with(conn, "ci get_single_rnti")

    def test_du_lost_restores_channel_on_error_and_leaves_dl_only_untouched(self):
        with patch.object(sys, "path", [str(LAB.parent), *sys.path]):
            import fade
        for ul, ready in (("1", False), ("1", True), ("0", True)):
            with self.subTest(ul=ul, ready=ready), contextlib.ExitStack() as stack:
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                stack.enter_context(patch.object(sys, "argv", ["fade.py", "2", "--du-lost", ul]))
                stack.enter_context(patch.object(sys, "stdin", io.StringIO("abcd\n")))
                stack.enter_context(patch.object(fade.socket, "create_connection"))
                stack.enter_context(patch.object(fade, "path_loss", return_value=10))
                stack.enter_context(patch.object(fade, "virtual_time", side_effect=[(0, 10), (1, 10), (20, 10)]))
                stack.enter_context(patch.object(fade.select, "select", return_value=([1] if ready else [], [], [])))
                loss = stack.enter_context(patch.object(fade, "set_path_loss"))
                release = stack.enter_context(patch.object(fade, "release_current_ue", side_effect=SystemExit(1)))
                with self.assertRaises(SystemExit):
                    fade.main()
                self.assertEqual(release.call_count, int(ready))
                self.assertEqual([call.args[-1] for call in loss.call_args_list], [65, 10] if ul == "1" else [])

    def test_delay_from_first_ue_event(self):
        script = r'''
source "$1" help >/dev/null
dc() {
    echo "ue | 1970-01-01T00:00:10.000Z RNTI 0x1234 Initiating RRC re-establishment"
    echo "ue | 1970-01-01T00:00:14.000Z RNTI 0xabcd Initiating RRC re-establishment"
}
date() { if [ "$1" = -d ]; then command date "$@"; else echo 18; fi; }
sleep() { echo "$1"; }
wait_ue_reestab_start start 5 15
'''
        proc = subprocess.run(["bash", "-c", script, "test", str(LAB)], capture_output=True, text=True,
                              check=True, timeout=5)
        delay, rnti = proc.stdout.splitlines()
        self.assertEqual(float(delay), 7)
        self.assertEqual(rnti, "1234")

    def test_capture_status(self):
        script = r'''
source "$1" help >/dev/null
runs_dir=$2 mode=$3 FADE_UL=0 capture_idle=0 capture_max=0
need_checkout() { :; }
ue_ip() { echo 12.1.1.2; }
serving_du() { echo oai-du; }
dc() {
  case "$*" in
    "pause oai-cuup") echo paused >> "$runs_dir/actions" ;;
    "unpause oai-cuup") echo resumed >> "$runs_dir/actions" ;;
    *pkill*) touch "$runs_dir/pingstop" ;;
    *"ping -D "*)
      if [ "$mode" != preflight_failed ]; then echo "[12.000] 64 bytes from host: icmp_seq=1"; fi
      for i in {1..200}; do [ ! -e "$runs_dir/pingstop" ] || return 0; command sleep .01; done ;;
  esac
}
sleep() { command sleep .1; }
telnet_cmd() {
  case "$*" in
    *get_single_rnti*) echo "single UE RNTI abcd" ;;
    *force_reestab*) echo forced >> "$runs_dir/actions" ;;
  esac
}
write_versions() { :; }
snapshot_logs() { for n in du du2 cucp cuup ue core; do : > "$1/$n.log"; done; }
if [ "$mode" = final ] || [ "$mode" = preflight_failed ]; then
  capture_post=0 capture_max=3
  capture_status() { echo analyzing >> "$runs_dir/actions"; echo "sessions=1 final=1 outcomes=E1_LATE"; }
  cmd_fault e1-pause
else
  dcs() { echo "ploss=65"; if [ "$mode" = trigger_error ]; then return 42; fi; }
  capture_status() { if [ "$mode" = analysis_error ]; then return 1; fi; echo "sessions=0 final=0 outcomes=-"; }
  cmd_rlf 2
fi
'''
        for stop, rc in (("preflight_failed", 1), ("trigger_error", 42), ("analysis_error", 1),
                         ("no_reestab", 0), ("final", 0)):
            with self.subTest(stop=stop), tempfile.TemporaryDirectory() as tmp:
                proc = subprocess.run(["bash", "-c", script, "test", str(LAB), tmp, stop],
                                      capture_output=True, text=True, timeout=10)
                self.assertEqual(proc.returncode, rc, proc.stderr)
                path, = Path(tmp).glob("*/params.txt")
                params = parse_params(path.read_text())
                self.assertEqual(params["stop"], stop)
                self.assertNotIn("last_check", path.read_text())
                self.assertFalse((path.parent / "summary.txt").exists())
                self.assertEqual("trigger" in params, stop != "preflight_failed")
                if stop == "trigger_error":
                    self.assertEqual(params["trigger_rc"], "42")
                if stop == "preflight_failed":
                    self.assertFalse((Path(tmp) / "actions").exists())
                if stop == "final":
                    actions = (Path(tmp) / "actions").read_text().splitlines()
                    self.assertEqual(actions, ["paused", "forced", "resumed", "analyzing", "analyzing"])
                    self.assertIn("E1_LATE", proc.stdout)
