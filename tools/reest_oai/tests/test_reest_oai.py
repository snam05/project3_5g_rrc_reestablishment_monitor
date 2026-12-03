"""Test reest_oai.py: fixture cắt từ run thật + biến thể tạo bằng cách xóa/chèn dòng log.

Tool chỉ đọc log gNB (du.log, du2.log, cucp.log, cuup.log). Fixture vẫn giữ ue.log, core.log làm đáp án: TestGnbOnly
kiểm kết quả không đổi khi xóa hai file này.

    python3 -m unittest discover -s tools/reest_oai/tests -v

Chuỗi chèn vào lấy đúng chuỗi LOG_* trong mã OAI 2026.w47 (vị trí ghi cạnh từng test).
"""

import contextlib
import io
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import reest_oai as ro  # noqa: E402

FIX = HERE / "fixtures"
RE_MONO = re.compile(r'Z (\d+\.\d{6}) \[')


def analyze(run_dir: Path) -> ro.ReestablishmentFlowAnalyzer:
    paths = {s: (str(run_dir / n) if (run_dir / n).exists() else None) for s, n in ro.LOG_FILES.items()}
    az = ro.ReestablishmentFlowAnalyzer(paths)
    az.run_analysis()
    return az


class Mut:
    """Bản sao fixture trong thư mục tạm, kèm các phép sửa dòng log."""

    def __init__(self, name: str):
        self.dir = Path(tempfile.mkdtemp(prefix="reest_oai_"))
        shutil.copytree(FIX / name, self.dir, dirs_exist_ok=True)

    def lines(self, f):
        return (self.dir / f).read_text().splitlines()

    def write(self, f, lines):
        (self.dir / f).write_text("\n".join(lines) + "\n")

    def delete(self, f, pattern, count=1):
        out, n = [], 0
        for ln in self.lines(f):
            if n < count and re.search(pattern, ln):
                n += 1
                continue
            out.append(ln)
        assert n == count, f"{f}: xóa {n}/{count} dòng '{pattern}'"
        self.write(f, out)

    def delete_xer_block(self, f, inner_pattern):
        """Xóa khối ASN1 START..END đầu tiên có dòng XER khớp inner_pattern."""
        ls = self.lines(f)
        start = None
        for i, ln in enumerate(ls):
            if "PRINT START" in ln:
                start = i
            elif start is not None and re.search(inner_pattern, ln):
                end = next(j for j in range(i, len(ls)) if "PRINT END" in ls[j])
                self.write(f, ls[:start] + ls[end + 1:])
                return
        raise AssertionError(f"{f}: không thấy khối XER '{inner_pattern}'")

    def insert_after(self, f, pattern, mod, lvl, func_line, msg, dt=0.000001, gate=None):
        """Chèn một dòng OAI ngay sau dòng khớp pattern (tìm sau dòng khớp gate nếu có), thời điểm = dòng đó + dt."""
        ls = self.lines(f)
        open_ = gate is None
        for i, ln in enumerate(ls):
            if not open_:
                open_ = re.search(gate, ln) is not None
                continue
            if re.search(pattern, ln):
                m = RE_MONO.search(ln)
                t = float(m.group(1)) + dt
                prefix = ln.split(" | ")[0]
                utc = ln.split(" | ")[1].split(" ")[0]
                new = f"{prefix} | {utc} {t:.6f} [{mod}] {lvl} ({func_line}) {msg}"
                self.write(f, ls[:i + 1] + [new] + ls[i + 1:])
                return
        raise AssertionError(f"{f}: không thấy '{pattern}'")

    def truncate_after(self, f, pattern):
        ls = self.lines(f)
        i = next(i for i, ln in enumerate(ls) if re.search(pattern, ln))
        self.write(f, ls[:i + 1])

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class Base(unittest.TestCase):
    def run_mut(self, mut: Mut):
        self.addCleanup(mut.cleanup)
        az = analyze(mut.dir)
        self.assertEqual(len(az.sessions), 1)
        return az.sessions[0]

    def status(self, s, msg_id):
        return s.by_id[msg_id].status


class TestParser(unittest.TestCase):
    def test_xer_blocks_attach_to_start_record(self):
        recs, _ = ro.parse_log_file(str(FIX / "success" / "du.log"), ro.Source.DU)
        f1 = [x for r in recs if r.xer_kind == "DEC" for x in r.xers if x.root == "F1AP-PDU"]
        procs = {x.proc for x in f1}
        self.assertTrue({7, 12}.issubset(procs), procs)
        dl = next(x for x in f1 if x.proc == 12 and x.ie_int(47) is not None)
        self.assertIsNotNone(dl.ie_int(41))

    def test_bare_rrc_xer(self):
        recs, _ = ro.parse_log_file(str(FIX / "success" / "cucp.log"), ro.Source.CUCP)
        msgs = {x.rrc_msg for r in recs if r.xer_kind == "BARE" for x in r.xers}
        self.assertIn("rrcReestablishmentComplete", msgs)
        self.assertIn("rrcReconfigurationComplete", msgs)

    def test_func_line_header(self):
        recs, _ = ro.parse_log_file(str(FIX / "success" / "cucp.log"), ro.Source.CUCP)
        anchor = next(r for r in recs if "Reestablishment RNTI" in r.msg)
        self.assertEqual(anchor.func, "rrc_handle_RRCReestabli")
        self.assertEqual(anchor.code_line, 1546)


class TestSuccess(Base):
    def test_success_all_messages_proven(self):
        s = analyze(FIX / "success").sessions[0]
        self.assertEqual(s.outcome, ro.Outcome.SUCCESS, s.outcome_reason)
        self.assertEqual(s.ctx.branch, "A")
        for r in s.results:
            self.assertIn(r.status, (ro.FlowStatus.SUCCESS, ro.FlowStatus.WARN, ro.FlowStatus.SKIPPED),
                          f"#{r.msg_def.msg_id} {r.status} {r.reason}")
            if r.msg_def.kind == "inter" and r.status != ro.FlowStatus.SKIPPED:
                self.assertTrue(r.ev("SEND") and r.ev("RECV"), f"#{r.msg_def.msg_id} thiếu một phía")
        for r in s.results:
            if r.status != ro.FlowStatus.SKIPPED:
                for role in ro.KIND_NEEDS.get(r.msg_def.kind, ()):
                    self.assertTrue(r.ev(role), f"#{r.msg_def.msg_id} ({r.msg_def.kind}) thiếu {role}")
        skipped = {r.msg_def.msg_id for r in s.results if r.status == ro.FlowStatus.SKIPPED}
        # cùng cell: bỏ qua các bước fallback (#9-#20), khác cell (#21, #22, #29, #38-#43)
        self.assertEqual(skipped, set(range(9, 23)) | {29} | set(range(38, 44)))
        self.assertEqual(s.by_id[1].status, ro.FlowStatus.SUCCESS)
        self.assertIsNotNone(s.ctx.t("t_ul_fail"))
        m = {k: v for k, v, _ in ro.session_metrics(s)}
        self.assertIsNotNone(m["cfg_recovery_ms = t_cfg - t_req"])
        self.assertIsNotNone(m["drb_recovery_ms = t_drb - t_req"])
        self.assertLess(s.ctx.t("t_req"), s.ctx.t("t_rrc"))
        self.assertLess(s.ctx.t("t_rrc"), s.ctx.t("t_cfg"))

    def test_f1_ids(self):
        s = analyze(FIX / "success").sessions[0]
        c = s.ctx
        self.assertEqual(c.old_du_ue_id, c.old_rnti)   # oldgNB-DU-UE-F1AP-ID = C-RNTI cũ ở OAI
        self.assertEqual(c.du_ue_id, c.new_rnti)
        self.assertEqual(c.lcid_reest, [2, 4])

    def test_replies_annotated(self):
        # Bản tin xuống UE chỉ có phía DU: bản tin UE gửi lên sau đó là xác nhận UE đã nhận
        s = analyze(FIX / "success").sessions[0]
        rep = lambda i: [(x[0], x[1]) for x in s.by_id[i].replies]
        self.assertEqual(rep(3), [(4, "SUCCESS")])
        self.assertEqual(rep(30), [(32, "SUCCESS")])
        self.assertEqual(rep(49), [(50, "SUCCESS")])
        self.assertEqual(rep(35), [(37, "SUCCESS")])
        self.assertEqual(rep(45), [(47, "SUCCESS")])
        self.assertEqual(rep(53), [(55, "SUCCESS")])


class TestMissingSide(Base):
    """Thiếu một phía của bản tin giữa hai node -> BLOCKED, không suy từ bước sau."""

    def test_du_no_xer_dl_rrc(self):
        m = Mut("success")
        m.delete_xer_block("du.log", r"<oldgNB-DU-UE-F1AP-ID>|<id>47</id>")
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 25), ro.FlowStatus.BLOCKED)
        self.assertIn("ASN1_debug", s.by_id[25].reason)
        self.assertEqual(s.outcome, ro.Outcome.FAILED)
        # sau #25: bước của trường hợp khác (khác cell) vẫn SKIPPED vì trường hợp đã biết ở #8, còn lại chưa xét
        after = {r.msg_def.msg_id: r.status for r in s.results[25:]}
        self.assertEqual({i for i, st in after.items() if st == ro.FlowStatus.SKIPPED}, {29} | set(range(38, 44)))
        self.assertTrue(all(st == ro.FlowStatus.NOT_ANALYZED for i, st in after.items() if i != 29 and not 38 <= i <= 43))

    def test_e1_response_missing_at_cucp(self):
        m = Mut("success")
        m.delete_xer_block("cucp.log", r"<BearerContextModificationResponse>")
        m.delete("cucp.log", r"RRC GNB Task Received E1AP_BEARER_CONTEXT_MODIFICATION_RESP")
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 47), ro.FlowStatus.BLOCKED)
        self.assertIn("RECV", s.by_id[47].reason)
        self.assertEqual(s.get_step_for_msg(47).step_id, 17)   # Response class 1 ở cùng bước với Request #45

    def test_no_reconfiguration_complete_at_du(self):
        # UE không gửi RRCReconfigurationComplete (hoặc không nhận RRCReconfiguration): DU không giao SDU SRB1 nào
        # sau RRCReconfiguration. Từ phía gNB chỉ thấy thiếu bản tin về ở bước 15.
        m = Mut("success")
        s0 = analyze(m.dir).sessions[0]
        t45 = s0.rt(45, "SEND")
        later = [ln for ln in m.lines("du.log") if re.search(rf"Delivering SDU \(ue_id {s0.ctx.new_rnti} is_srb 1 rb_id 1\)", ln)
                 and float(RE_MONO.search(ln).group(1)) > t45]
        m.write("du.log", [ln for ln in m.lines("du.log") if ln not in later])
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 49), ro.FlowStatus.SUCCESS)
        self.assertEqual(self.status(s, 50), ro.FlowStatus.BLOCKED)
        self.assertEqual(s.get_step_for_msg(50).step_id, 19)
        self.assertEqual([(x[0], x[1]) for x in s.by_id[49].replies], [(50, "BLOCKED")])

    def test_no_msg4_ack(self):
        # UE không nhận Msg4 (RRCReestablishment): DU không có HARQ ACK của Msg4
        m = Mut("success")
        m.delete("du.log", r"Received Ack of Msg4\. CBRA procedure succeeded")
        s = self.run_mut(m)
        self.assertEqual(s.blocked_at.msg_def.msg_id, 30)
        self.assertEqual(s.get_step_for_msg(30).step_id, 13)


class TestBranches(Base):
    def test_fallback_no_context(self):
        # rrc_gNB.c:1600; context không còn -> không gửi NGAP release (rrc_gNB.c:1762)
        m = Mut("success")
        m.insert_after("cucp.log", r"Reestablishment RNTI \w+ req C-RNTI", "NR_RRC", "E",
                       "rrc_handle_RRCReestabli:1600",
                       "NR_RRCReestablishmentRequest without UE context, fallback to RRC setup")
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 8), ro.FlowStatus.FALLBACK)
        self.assertTrue(all(s.by_id[i].status == ro.FlowStatus.SKIPPED for i in range(9, 16)))
        self.assertTrue(all(s.by_id[i].status == ro.FlowStatus.SKIPPED for i in range(21, 59)))
        # Fixture không có RRCSetup thật: #16 phải BLOCKED chứ không được coi là thành công.
        self.assertEqual(self.status(s, 16), ro.FlowStatus.BLOCKED)

    def test_drop_invalid_crnti(self):
        m = Mut("success")
        m.insert_after("cucp.log", r"Reestablishment RNTI \w+ req C-RNTI", "NR_RRC", "E",
                       "rrc_handle_RRCReestabli:1561",
                       "C-RNTI ffff out of range (0x1-0xffef)  rejecting RRCReestablishmentRequest")
        s = self.run_mut(m)
        self.assertEqual(s.outcome, ro.Outcome.DROPPED)

    def test_unexpected_du_ue_id(self):
        # f1ap_cu_rrc_message_transfer.c:98
        m = Mut("success")
        m.insert_after("cucp.log", r"CU_handle_UL_RRC_MESSAGE_TRANSFER", "F1AP", "E", "CU_handle_UL_RRC_MESSAG:98",
                       "unexpected DU UE ID 15253 received, expected it to be 38347", gate=r"Reestablishment RNTI")
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 33), ro.FlowStatus.BLOCKED)

    def test_empty_cellgroupconfig(self):
        # rrc_gNB.c:3074
        m = Mut("success")
        m.delete("cucp.log", r"storing CellGroupConfig")
        m.insert_after("cucp.log", r"RRC GNB Task Received F1AP_UE_CONTEXT_MODIFICATION_RESP", "NR_RRC", "W",
                       "rrc_CU_process_ue_cont:3074",
                       "hack: UE 1: ignore empty CellGroupConfig in UEContextModificationResponse")
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 37), ro.FlowStatus.BLOCKED)

    def test_only_one_lcid(self):
        # mac_rrc_dl_handler.c:894
        m = Mut("success")
        m.insert_after("du.log", r"include CellGroupConfig in DU to CU transfer IE", "NR_MAC", "E",
                       "ue_context_modification:894",
                       "UE 95cb: re-establishment with only one LCID, ignoring UE Context Modification Request", dt=-0.000001)
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 36), ro.FlowStatus.BLOCKED)

    def test_old_ue_gone_at_du(self):
        # mac_rrc_dl_handler.c:1151
        m = Mut("success")
        m.delete("du.log", r"Remove NR rnti 0x3995")
        m.delete("du.log", r"Update old UE ID")
        m.delete("du.log", r"Updated tunnels from UEid")
        m.insert_after("du.log", r"ASN1 DECODER PRINT END", "NR_MAC", "W", "dl_rrc_message_transf:1151",
                       "DL RRC Message Transfer: old gNB-DU UE F1AP ID 3995 has no matching UE-associated "
                       "F1-connection, nothing to relese")
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 26), ro.FlowStatus.WARN)
        self.assertEqual(self.status(s, 27), ro.FlowStatus.SKIPPED)
        self.assertEqual(self.status(s, 28), ro.FlowStatus.SKIPPED)

    def test_reconfiguration_complete_without_transaction(self):
        # rrc_gNB.c:2337
        m = Mut("success")
        m.insert_after("cucp.log", r"Received RRCReconfigurationComplete", "RRC", "E", "handle_rrcReconfigurat:2337",
                       "UE 1: Received RRC Reconfiguration Complete with xid 1 while no transaction is ongoing",
                       dt=-0.000001, gate=r"Reestablishment RNTI")
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 52), ro.FlowStatus.BLOCKED)


class TestIncomplete(Base):
    def test_logs_end_after_t_rrc(self):
        m = Mut("success")
        for f in ("du.log", "cucp.log", "cuup.log", "ue.log"):
            ls = m.lines(f)
            t_rrc = None
            for ln in m.lines("cucp.log"):
                if "Received RRCReestablishmentComplete" in ln:
                    t_rrc = float(RE_MONO.search(ln).group(1))
            keep = [ln for ln in ls if not RE_MONO.search(ln) or float(RE_MONO.search(ln).group(1)) <= t_rrc]
            m.write(f, keep)
        s = self.run_mut(m)
        self.assertEqual(s.outcome, ro.Outcome.INCOMPLETE, s.outcome_reason)


class TestLabRuns(Base):
    """Fixture cắt từ các kịch bản trên lab (nếu đã sinh)."""

    def check(self, name, outcome):
        d = FIX / name
        if not d.exists():
            self.skipTest(f"chưa có fixture {name}")
        s = analyze(d).sessions[0]
        self.assertEqual(s.outcome, outcome, s.outcome_reason)
        return s

    def test_t311_idle(self):
        # Fade dài hơn T311: DU thấy UL failure, CU-CP không nhận request nào với C-RNTI đó trong 15 s
        s = self.check("t311_idle", ro.Outcome.NO_REEST)
        self.assertIsNone(s.anchor)
        self.assertEqual(self.status(s, 1), ro.FlowStatus.SUCCESS)
        self.assertEqual(s.blocked_at.msg_def.msg_id, 2)
        self.assertIn("UE không re-establish", s.outcome_reason)

    def test_force_reestab(self):
        # DU "ci force_reestab": reset RLC SRB1/DRB1, UE re-establish không qua fade
        s = self.check("reestab", ro.Outcome.SUCCESS)
        self.assertEqual(s.ctx.branch, "A")

    def test_fallback_after_ngap_release(self):
        # CU-CP "rrc ctx_rel_req" khi UE đang re-establish: context đã bị xóa -> fallback, không NGAP release lần 2
        s = self.check("fallback", ro.Outcome.FALLBACK_RRCSETUP)
        self.assertTrue(all(s.by_id[i].status == ro.FlowStatus.SKIPPED for i in range(9, 16)))
        self.assertTrue(any("release qua NGAP trước t_req" in t for t, _ in s.context_notes))
        # RRCSetup -> RRCSetupComplete chỉ bằng log gNB (Msg4 + ACK ở DU, SRB1 ở DU, F1 UL, RRC ở CU-CP)
        for i in range(16, 21):
            self.assertEqual(self.status(s, i), ro.FlowStatus.SUCCESS, f"#{i} {s.by_id[i].reason}")
        self.assertEqual([(x[0], x[1]) for x in s.by_id[17].replies], [(18, "SUCCESS")])
        self.assertIsNotNone(s.ctx.t("t_setup"))

    def test_du_lost_only_one_lcid(self):
        # DU "ci force_ue_release <cũ>": DU không gộp được UE cũ, rồi bỏ UE Context Modification (mac_rrc_dl_handler.c:894)
        s = self.check("du_lost", ro.Outcome.FAILED)
        self.assertEqual(self.status(s, 26), ro.FlowStatus.WARN)
        self.assertEqual(s.blocked_at.msg_def.msg_id, 36)

    def test_no_xer_old_run(self):
        s = self.check("no_xer", ro.Outcome.FAILED)
        self.assertEqual(s.blocked_at.msg_def.msg_id, 25)


class TestCapture(Base):
    """Chế độ --check của lab.sh: phát lại fixture như lúc đang thu (cắt mọi log tại mốc UTC T, bước 1 s).
    Một khi --check báo final=1 thì kết luận phải trùng kết luận trên log đầy đủ (không chốt "chặn" sớm)."""

    RE_UTC = re.compile(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+Z)')

    def check(self, d: Path, gap: float) -> str:
        buf = io.StringIO()
        old = ro.INCOMPLETE_GAP
        try:
            with contextlib.redirect_stdout(buf):
                ro.main([str(d), "--check", "--gap", str(gap)])
        finally:
            ro.INCOMPLETE_GAP = old
        return buf.getvalue().strip()

    def replay(self, name: str):
        src = FIX / name
        full = self.check(src, ro.INCOMPLETE_GAP).split("outcomes=")[1]
        files = {}
        for f in ("ue.log", "du.log", "du2.log", "cucp.log", "cuup.log", "core.log"):
            if (src / f).exists():
                files[f] = [(ro.utc_epoch(m.group(1)) if (m := self.RE_UTC.search(l)) else None, l)
                            for l in (src / f).read_text().splitlines(True)]
        ts = [t for v in files.values() for t, _ in v if t]
        finals = []
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            t = min(ts) + 1.0
            while t <= max(ts) + 1.0:
                for f, v in files.items():
                    (td / f).write_text("".join(l for tl, l in v if tl is None or tl <= t))
                st = self.check(td, 5.0)
                if "final=1" in st:
                    finals.append(st.split("outcomes=")[1])
                t += 1.0
        self.assertTrue(all(o == full for o in finals), f"{name}: chốt sai khi đang thu: {set(finals)} != {full}")
        return full, finals

    def test_success_never_concludes_early(self):
        full, finals = self.replay("success")
        self.assertEqual(full, "SUCCESS")
        self.assertTrue(finals, "phải có lúc --check báo final=1")

    def test_t311_idle_never_concludes_early(self):
        self.assertEqual(self.replay("t311_idle")[0], "NO_REESTABLISHMENT")

    def test_fallback_never_concludes_early(self):
        self.assertEqual(self.replay("fallback")[0], "FALLBACK_RRCSETUP")

    def test_du_lost_never_concludes_early(self):
        self.assertEqual(self.replay("du_lost")[0], "FAILED")

    def test_cell_change_never_concludes_early(self):
        self.assertEqual(self.replay("cell_change")[0], "SUCCESS")


class TestTwoDu(Base):
    """Lab 2 DU (oai-du PCI 0, oai-du2 PCI 1, cùng CU-CP/CU-UP). Fixture:
    cell_change   lab.sh scenario cell-change: UE từ du.log (PCI 0) sang du2.log (PCI 1), nhánh B rrc_gNB.c:1679
    same_cell_du2 lab.sh rlf 2.0 khi UE ở du2.log: nhánh A, cùng cell"""

    def ev_src(self, res, role):
        return {e.rec.source for e in res.ev(role)}

    def test_cell_change_other_du(self):
        s = analyze(FIX / "cell_change").sessions[0]
        c = s.ctx
        self.assertEqual(s.outcome, ro.Outcome.SUCCESS, s.outcome_reason)
        self.assertEqual((c.branch, c.cell_change, c.pci, c.pci_new), ("B", ro.CellChange.OTHER_DU, 0, 1))
        self.assertEqual((s.du_old, s.du_new), (ro.Source.DU, ro.Source.DU2))
        self.assertIn("PCI 0 (du.log) -> PCI 1 (du2.log)", ro.cell_change_text(s))
        # Msg3 (DU nhận), F1 Initial UL ở DU mới
        self.assertEqual(self.ev_src(s.by_id[4], "RECV"), {ro.Source.DU2})
        self.assertEqual(self.ev_src(s.by_id[6], "SEND"), {ro.Source.DU2})
        # UL failure của UE cũ ở DU cũ
        self.assertEqual(self.ev_src(s.by_id[1], "PROC"), {ro.Source.DU})
        # #21 UEContextReleaseCommand: gửi ở CU-CP, nhận ở DU cũ; #22 Complete: DU cũ gửi, CU-CP nhận (cùng bước 8)
        r9, r10 = s.by_id[21], s.by_id[22]
        self.assertEqual((r9.status, r10.status), (ro.FlowStatus.SUCCESS, ro.FlowStatus.SUCCESS))
        self.assertEqual(self.ev_src(r9, "RECV"), {ro.Source.DU})
        self.assertEqual(self.ev_src(r10, "SEND"), {ro.Source.DU})
        self.assertEqual(self.ev_src(r10, "RECV"), {ro.Source.CUCP})
        self.assertLess(r9.t, r10.t)
        # DU mới không có UE cũ: OAI chỉ ghi log, không gộp context
        self.assertEqual(s.by_id[29].status, ro.FlowStatus.SUCCESS)
        self.assertEqual(self.ev_src(s.by_id[29], "RECV"), {ro.Source.DU2})
        self.assertEqual(self.status(s, 26), ro.FlowStatus.SKIPPED)
        self.assertEqual(self.status(s, 28), ro.FlowStatus.SKIPPED)
        # UEContextSetup (proc 5) thay UEContextModification query (proc 7)
        r34, r36 = s.by_id[38], s.by_id[40]
        self.assertIn("UEContextSetupRequest", r34.name)
        self.assertEqual([e.xer.proc for e in r34.ev("RECV") if e.xer], [5])
        self.assertEqual(self.ev_src(r34, "RECV"), {ro.Source.DU2})
        self.assertEqual([e.xer.proc for e in r36.ev("RECV") if e.xer], [5])
        # E1 thứ nhất có XER bị luồng khác chen vào, vẫn đọc được pDCP-Reestablishment = true
        self.assertTrue(s.by_id[41].details["pDCP_Reestablishment"])
        self.assertEqual(s.by_id[41].warnings, [])

    def test_two_e1_exchanges_branch_b(self):
        # Nhánh B: CU-CP báo CU-UP hai lần (rrc_gNB.c:2869 sau UEContextSetupResponse, rrc_gNB.c:1102 khi dựng
        # RRCReconfiguration). Mỗi Request ghép với đúng Response của nó, không dùng chung dòng log.
        s = analyze(FIX / "cell_change").sessions[0]
        for i in (41, 42, 43, 45, 46, 47):
            self.assertEqual(self.status(s, i), ro.FlowStatus.SUCCESS, f"#{i} {s.by_id[i].reason}")
        lines = lambda i: {(e.rec.source, e.rec.line) for e in s.by_id[i].evidence}
        for a, b in ((41, 45), (42, 46), (43, 47)):
            self.assertFalse(lines(a) & lines(b), f"#{a} và #{b} dùng chung dòng log")
        for a, b in ((41, 45), (43, 47)):
            for role in ("SEND", "RECV"):
                self.assertLess(min(e.rec.mono for e in s.by_id[a].ev(role)),
                                min(e.rec.mono for e in s.by_id[b].ev(role)), f"#{a}/#{b} {role}")
        self.assertEqual(len(s.ctx.e1x), 2)
        self.assertEqual([(x[0], x[1]) for x in s.by_id[41].replies], [(43, "SUCCESS")])
        self.assertEqual([(x[0], x[1]) for x in s.by_id[45].replies], [(47, "SUCCESS")])

    def test_old_du_side_required(self):
        # Thiếu phía DU cũ nhận UEContextReleaseCommand: #21 chặn, chỉ ra du.log
        m = Mut("cell_change")
        m.delete_xer_block("du.log", r"UEContextReleaseCommand")
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 21), ro.FlowStatus.BLOCKED)
        self.assertIn("@du.log", s.by_id[21].reason)

    def test_missing_du2_log_is_not_success(self):
        # Không có log DU mới: không được kết luận SUCCESS từ phía CU-CP
        m = Mut("cell_change")
        (m.dir / "du2.log").unlink()
        s = self.run_mut(m)
        self.assertEqual(s.outcome, ro.Outcome.FAILED)
        self.assertEqual(s.get_step_for_msg(s.blocked_at.msg_def.msg_id).step_id, 2)

    def test_interleaved_line_still_parsed(self):
        # Thụt lề của XER luồng khác dính trước dòng log (gặp ở run 20261202T161846Z-sc-cell-change)
        m = Mut("cell_change")
        ls = m.lines("cucp.log")
        i = next(i for i, l in enumerate(ls) if "Generate RRCReconfiguration after re-establishment" in l)
        j = next(j for j in range(i, len(ls)) if "CU send DL_RRC_MESSAGE_TRANSFER" in ls[j])
        ls[j] = re.sub(r'Z (\d+\.\d{6}) \[', lambda mm: "Z" + " " * 24 + mm.group(1) + " [", ls[j])
        m.write("cucp.log", ls)
        s = self.run_mut(m)
        self.assertEqual(s.outcome, ro.Outcome.SUCCESS, s.outcome_reason)

    def test_same_cell_on_du2(self):
        s = analyze(FIX / "same_cell_du2").sessions[0]
        self.assertEqual(s.outcome, ro.Outcome.SUCCESS, s.outcome_reason)
        self.assertEqual((s.ctx.branch, s.ctx.cell_change), ("A", ro.CellChange.SAME_CELL))
        self.assertEqual((s.du_old, s.du_new), (ro.Source.DU2, ro.Source.DU2))
        self.assertEqual(self.status(s, 21), ro.FlowStatus.SKIPPED)
        self.assertEqual(self.ev_src(s.by_id[27], "SEND"), {ro.Source.DU2})

    def test_ul_rrc_paired_by_size(self):
        # Có cell lân cận nên UE gửi MeasurementReport ngay sau RRCReconfigurationComplete; DU gửi 2 bản UL liền
        # nhau trước khi CU-CP nhận bản đầu. #51 phải ghép với bản size 8, không phải MeasurementReport.
        s = analyze(FIX / "same_cell_du2").sessions[0]
        r = s.by_id[51]
        self.assertEqual(r.status, ro.FlowStatus.SUCCESS)
        self.assertEqual(r.details["size"], 8)
        ind = next(e for e in r.ev("RECV") if "pdcp_data_ind" in e.rec.msg)
        self.assertIn("with size 8", ind.rec.msg)
        xer = next(e for e in r.ev("RECV") if e.xer)
        nxt = s.find(ro.Source.CUCP, r'calling pdcp_data_ind for SRB', xer.rec.mono, ind.rec.mono + 1)
        self.assertEqual(nxt.rec.line, ind.rec.line, "giữa XER đã chọn và pdcp_data_ind size 8 không được có bản khác")

    def test_other_cell_same_du_fallback(self):
        # rrc_gNB.c:1719: PCI khác nhưng cùng DU -> fallback RRCSetup (lab không tạo được: mỗi DU một cell)
        m = Mut("success")
        m.insert_after("cucp.log", r"Reestablishment RNTI \w+ req C-RNTI", "NR_RRC", "I", "rrc_handle_RRCReestabli:1719",
                       "RRC Reestablishment Request from different physCellId (1) than current physCellId (0), "
                       "fallback to RRC setup")
        s = self.run_mut(m)
        self.assertEqual(self.status(s, 8), ro.FlowStatus.FALLBACK)
        self.assertEqual(s.ctx.cell_change, ro.CellChange.OTHER_CELL_SAME_DU)


def snapshot(az: ro.ReestablishmentFlowAnalyzer):
    """Kết quả phân tích đủ chi tiết để so: kết luận, nhánh, trạng thái và dòng bằng chứng của từng bản tin."""
    return [(s.outcome, s.outcome_reason, s.ctx.branch, sorted(s.ctx.marks.items()),
             [(r.msg_def.msg_id, r.status, r.reason, sorted((e.role, e.rec.source.name, e.rec.line) for e in r.evidence))
              for r in s.results]) for s in az.sessions]


class TestGnbOnly(unittest.TestCase):
    """Tool chỉ dùng log gNB: xóa ue.log, core.log khỏi thư mục run thì kết quả phải giống hệt."""

    def test_same_result_without_ue_and_core_logs(self):
        for d in sorted(p for p in FIX.iterdir() if p.is_dir()):
            with self.subTest(fixture=d.name):
                self.assertTrue((d / "ue.log").exists(), "fixture phải còn ue.log để test có nghĩa")
                full = snapshot(analyze(d))
                with tempfile.TemporaryDirectory() as td:
                    for f in d.iterdir():
                        if f.name not in ("ue.log", "core.log"):
                            shutil.copy(f, Path(td) / f.name)
                    self.assertEqual(snapshot(analyze(Path(td))), full)

    def test_no_ue_or_core_source(self):
        self.assertEqual(set(ro.LOG_FILES.values()), {"du.log", "du2.log", "cucp.log", "cuup.log"})
        with self.assertRaises(SystemExit):
            ro.main(["--ue", "x"])

    def test_paths_need_gnb_logs_only(self):
        with tempfile.TemporaryDirectory() as td:
            for f in ("du.log", "cucp.log", "cuup.log"):
                shutil.copy(FIX / "success" / f, Path(td) / f)
            args = type("A", (), dict(run_dir=td, du=None, du2=None, cucp=None, cuup=None))()
            paths = ro.resolve_paths(args)
            self.assertEqual({s for s, p in paths.items() if p}, {ro.Source.DU, ro.Source.CUCP, ro.Source.CUUP})


class TestPairing(unittest.TestCase):
    """Bảng cặp đi -> về (REPLIES) theo lớp thủ tục trong ASN.1 của OAI (F1AP R16.21.0, E1AP 38463-g80, NGAP 15.8.0)."""

    @classmethod
    def setUpClass(cls):
        cls.step_of = {i: st.step_id for st in ro.create_business_steps() for i in st.msg_ids}
        cls.md = ro.CALL_FLOW_BY_ID

    def test_every_message_in_one_step(self):
        ids = [i for st in ro.create_business_steps() for i in st.msg_ids]
        self.assertEqual(sorted(ids), list(range(1, len(ro.CALL_FLOW_MESSAGES) + 1)))

    def test_class1_response_in_same_step(self):
        for req, resp, text in ro.REPLIES:
            if self.md[req].iface.endswith("-C1") and self.md[resp].iface == self.md[req].iface:
                self.assertEqual(self.step_of[req], self.step_of[resp], f"#{req} -> #{resp} ({text})")

    def test_every_class1_message_paired(self):
        paired = {i for req, resp, _ in ro.REPLIES for i in (req, resp)}
        for m in ro.CALL_FLOW_MESSAGES:
            if m.iface.endswith("-C1"):
                self.assertIn(m.msg_id, paired, f"#{m.msg_id} {m.name} (class 1) không có cặp")

    def test_every_downlink_to_ue_confirmed_later(self):
        for m in ro.CALL_FLOW_MESSAGES:
            if m.kind == "uu_dl":
                resps = [resp for req, resp, _ in ro.REPLIES if req == m.msg_id]
                self.assertTrue(resps, f"#{m.msg_id} {m.name}: bản tin xuống UE không có bản tin về")
                for resp in resps:
                    self.assertEqual(self.md[resp].kind, "uu_ul", f"#{m.msg_id} -> #{resp}")
                    self.assertGreaterEqual(self.step_of[resp], self.step_of[m.msg_id])

    def test_ngap_request_answered(self):
        # NGAP UEContextReleaseRequest là class 2: AMF trả lời bằng UEContextReleaseCommand (class 1, có Complete)
        self.assertIn((9, 10), [(a, b) for a, b, _ in ro.REPLIES])
        self.assertIn((10, 13), [(a, b) for a, b, _ in ro.REPLIES])

    def test_kinds_and_ifaces_consistent(self):
        for m in ro.CALL_FLOW_MESSAGES:
            self.assertIn(m.kind, ro.KIND_ICON)
            if m.kind in ("uu_ul", "uu_dl"):
                self.assertEqual(m.iface, "Uu", m.name)
            if m.kind.startswith("ngap"):
                self.assertTrue(m.iface.startswith("NGAP"), m.name)
            if m.iface.startswith(("F1AP", "E1AP", "F1-U")):
                self.assertEqual(m.kind, "inter", m.name)


class TestLogFormats(unittest.TestCase):
    def test_msg4_slot_padding(self):
        # OAI in "feedback at %4d.%2d": slot < 10 thành "559. 7". Mẫu cũ (\S+) bỏ sót dòng này nên phiên bị FAILED ở
        # bước 13 (gặp ở 20261203T080809Z, 20261203T081551Z). Đổi slot Msg4 của fixture sang dạng có khoảng trắng.
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "run"
            shutil.copytree(FIX / "success", d)
            du = d / "du.log"
            text = du.read_text()
            self.assertIn("feedback at  559.17,", text)
            du.write_text(text.replace("feedback at  559.17,", "feedback at  559. 7,"))
            s = analyze(d).sessions[0]
            self.assertEqual(s.outcome, ro.Outcome.SUCCESS, s.outcome_reason)
            self.assertEqual(s.by_id[30].status, ro.FlowStatus.SUCCESS)

class TestCases(unittest.TestCase):
    """Sơ đồ có đủ bước của ba trường hợp (fallback, cùng cell, khác cell); phiên vào trường hợp nào thì bước của
    trường hợp khác SKIPPED, kèm lý do nói rõ phiên thuộc trường hợp nào."""

    def steps_by_case(self, s):
        out = {}
        for st in s.business_steps:
            out.setdefault(st.case, set()).add(st.status)
        return out

    def check(self, fixture, case, ok_cases):
        s = analyze(FIX / fixture).sessions[0]
        self.assertEqual(ro.session_case(s), case)
        st = self.steps_by_case(s)
        for cs in ("fallback", "same", "other", "reest"):
            if cs in ok_cases:
                self.assertTrue(st[cs] & {ro.StepStatus.PASS, ro.StepStatus.WARN}, f"{fixture}: bước {cs} {st[cs]}")
            else:
                self.assertEqual(st[cs], {ro.StepStatus.SKIPPED}, f"{fixture}: bước {cs} phải bỏ qua")
        return s

    def test_all_cases_have_steps(self):
        cases = {st.case for st in ro.create_business_steps()}
        self.assertEqual(cases, {"", "fallback", "same", "other", "reest"})

    def test_same_cell_skips_other_cases(self):
        s = self.check("success", "same", {"same", "reest"})
        self.assertIn("phiên này cùng cell", s.by_id[29].reason)
        self.assertIn("phiên này cùng cell", s.by_id[9].reason)

    def test_other_cell_skips_other_cases(self):
        s = self.check("cell_change", "other", {"other", "reest"})
        self.assertIn("phiên này khác cell", s.by_id[26].reason)
        self.assertIn("phiên này khác cell", s.by_id[35].reason)

    def test_fallback_skips_reestablishment_cases(self):
        s = self.check("fallback", "fallback", {"fallback"})
        self.assertIn("phiên này fallback", s.by_id[23].reason)
        self.assertEqual(s.business_steps[6].status, ro.StepStatus.PASS)   # bước 7 RRCSetup -> Complete

    def test_case_unknown_before_validation(self):
        # Phiên dừng trước #8 (UE không re-establish): không biết trường hợp, các bước sau là chưa xét, không phải bỏ qua
        s = analyze(FIX / "t311_idle").sessions[0]
        self.assertIsNone(ro.session_case(s))
        self.assertTrue(all(st.status == ro.StepStatus.INCOMPLETE for st in s.business_steps[2:]))


class TestUlFailureSessions(unittest.TestCase):
    """Phiên dựa trên UL failure ở DU (không cần log UE)."""

    def test_ue_recovers_by_ra_crnti_no_session(self):
        # UE tự hồi: DU nhận MAC CE C-RNTI của chính RNTI bị UL failure (gNB_scheduler_ulsch.c:388, :939)
        m = Mut("t311_idle")
        rnti = re.search(r"UE (\w{4}): Detected UL Failure", "\n".join(m.lines("du.log"))).group(1)
        m.insert_after("du.log", r"Detected UL Failure", "NR_MAC", "A", "nr_rx_ra_sdu_rx:939",
                       f" 100.19 RA with C-RNTI {rnti} complete", dt=1.0)
        m.insert_after("du.log", r"Detected UL Failure", "NR_MAC", "A", "lcid_crnti_lookahead:388",
                       f"Received a MAC CE for C-RNTI with {rnti}", dt=0.999)
        try:
            self.assertEqual(analyze(m.dir).sessions, [])
        finally:
            m.cleanup()

    def test_ngap_release_chain_matches_gnb_logs(self):
        # Chuỗi #9-#15 (fallback_rrc_setup còn context cũ, rrc_gNB.c:1762) chưa chạy được trên lab trong một
        # re-establishment; fixture fallback có đúng chuỗi này ngay trước t_req (CU-CP "rrc ctx_rel_req"). Đặt mốc ở
        # dòng NGAP_UE_CONTEXT_RELEASE_REQ để kiểm các mẫu log của #9-#15 với log gNB thật.
        az = analyze(FIX / "fallback")
        real = az.sessions[0]
        req = next(r for r in az.sorted_records(ro.Source.CUCP)[0] if "Received message NGAP_UE_CONTEXT_RELEASE_REQ" in r.msg)
        fake = re.search(ro.RE_ANCHOR, f"Reestablishment RNTI {ro.hx(real.ctx.new_rnti)} req C-RNTI "
                                       f"{ro.hx(real.ctx.old_rnti)} physCellId 0 cause Other Failure")
        S = ro.ProcedureSession(az, 99, ro.Hit(req, fake), None, float("inf"))
        S.pick_dus()
        S.mode, S.ctx.branch, S.ctx.fallback_reason = "fallback", "FALLBACK", "shortMAC-I sai"
        for i in range(9, 16):
            md = ro.CALL_FLOW_BY_ID[i]
            res = ro.MessageResult(md)
            S.results.append(res)
            S.by_id[i] = res
            md.handler(S, res)
            self.assertEqual(res.status, ro.FlowStatus.NOT_ANALYZED, f"#{i} {res.reason}")
            self.assertEqual(res.missing, [], f"#{i} thiếu {res.missing}")
            for role in ro.KIND_NEEDS.get(md.kind, ()):
                self.assertTrue(res.ev(role), f"#{i} thiếu {role}")
        t = lambda i, role: min(e.rec.mono for e in S.by_id[i].ev(role))
        self.assertLess(t(9, "SEND"), t(10, "RECV"))
        self.assertLess(t(11, "SEND"), t(12, "RECV"))
        self.assertLess(t(14, "SEND"), t(15, "RECV"))


if __name__ == "__main__":
    unittest.main()
