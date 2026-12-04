"""Mỗi nhánh code gNB trong docs/ban-tin-va-nhanh-log-gnb.pdf là một test (bảng ở branches.py).

Cách làm một test: lấy bộ log nền (fixtures/<base>, cắt từ run thật), sửa đúng như gNB in ở nhánh đó (thêm, thay hoặc
xóa dòng), chạy tool, rồi kiểm kết luận theo hành vi của gNB:

  OK       dòng của nhánh bình thường có trong log nền: bản tin đi tiếp, tool dùng đúng dòng đó làm bằng chứng
  STOP     gNB dừng thủ tục vì lỗi: bản tin BLOCKED và tool chỉ ra đúng dòng lỗi đó
  DROP     CU-CP bỏ yêu cầu: BLOCKED, kết luận DROPPED, chỉ ra dòng lỗi
  MISS     nhánh không in log, bản tin không xảy ra: BLOCKED
  FB       CU-CP chuyển sang RRCSetup: #8 FALLBACK, chỉ ra dòng fallback
  WARN     gNB cảnh báo rồi vẫn đi tiếp: bản tin WARN, chỉ ra dòng cảnh báo
  RETRY    OAI tự thử lại, lần sau thành công: không kết luận lỗi, kết luận phiên như log nền
  IGNORE   dòng không thuộc re-establishment này: kết luận phiên và trạng thái bản tin như log nền
  SKIP     nhánh của trường hợp khác: bản tin SKIPPED
  NOREEST  CU-CP không nhận/không xử lý được yêu cầu: tool không mở phiên re-establishment (không có dòng neo); kết
           luận NO_REESTABLISHMENT, hoặc INCOMPLETE nếu log nền ngắn hơn 15 s sau UL failure
  HALT     gNB dừng hẳn (assert): log của node đó kết thúc, bản tin INCOMPLETE

Nhánh lỗi chỉ thay dòng của chính bản tin đó; dòng của các bản tin sau trong log nền giữ nguyên. Với "at", kết luận
được kiểm ở bản tin #at (nhánh in ở bản tin này nhưng làm bản tin #at không xảy ra).

Dòng chèn vào là dòng in trong PDF (cột "Log gNB in ra"), chỉ đổi tên container, thời gian và RNTI/UE ID cho khớp phiên
của log nền. test_log_format kiểm mỗi dòng đó khớp chuỗi định dạng của lệnh LOG ở file:dòng ghi kèm trong OAI 2026.w47.

    python3 -m unittest discover -s tools/reest_oai/tests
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
sys.path.insert(0, str(HERE))
import reest_oai as ro  # noqa: E402
import oai_src  # noqa: E402
from branches import BASES, BRANCHES  # noqa: E402

FIX = HERE / "fixtures"
FS = ro.FlowStatus
OK_ST = (FS.SUCCESS, FS.WARN, FS.FALLBACK)

# RNTI / UE ID của phiên mẫu trong PDF (20261202T161701Z-rlf-split = fixtures/same_cell)
SAMPLE = {"new": "eb66", "new_dec": "60262", "old": "9fc0", "old_dec": "40896"}

RE_LINE = re.compile(r'^(?P<cont>\S+)\s*\| (?P<utc>\S+) (?P<mono>\d+\.\d+) (?P<rest>\[\w+\]\s+\w \((?P<func>[^:()]+):'
                     r'(?P<cl>\d+)\)\s?(?P<msg>.*))$')
RE_MONO = re.compile(r'Z (\d+\.\d{6}) \[')


def analyze(run_dir: Path):
    paths = {s: (str(run_dir / n) if (run_dir / n).exists() else None) for s, n in ro.LOG_FILES.items()}
    with contextlib.redirect_stdout(io.StringIO()):
        az = ro.ReestablishmentFlowAnalyzer(paths)
        az.run_analysis()
    return az


_BASE = {}
_TMP = Path(tempfile.mkdtemp(prefix="reest_bases_"))


def base_dir(name: str) -> Path:
    """Thư mục log nền: fixtures/<name>, hoặc dựng một lần từ BASES."""
    if name not in BASES:
        return FIX / name
    d = _TMP / name
    if not d.exists():
        src, ops = BASES[name]
        run = Run(dict(base=src, log=""), into=d)
        for op in ops:
            getattr(run, op[0])(*op[1:])
    return d


def base_info(name: str):
    """Phân tích log nền một lần: file theo vai trò, RNTI/UE ID, trạng thái gốc."""
    if name not in _BASE:
        az = analyze(base_dir(name))
        assert len(az.sessions) == 1, name
        s = az.sessions[0]
        c = s.ctx
        files = {"CU": "cucp.log", "UP": "cuup.log", "DU": ro.LOG_FILES[s.du_new], "DUO": ro.LOG_FILES[s.du_old]}
        ids = {}
        if c.new_rnti is not None:
            ids.update(new=ro.hx(c.new_rnti), new_dec=str(c.new_rnti))
        if c.old_rnti is not None:
            ids.update(old=ro.hx(c.old_rnti), old_dec=str(c.old_rnti))
        _BASE[name] = dict(files=files, ids=ids, outcome=s.outcome,
                           status={r.msg_def.msg_id: r.status for r in s.results})
    return _BASE[name]


def localize(text: str, base: str) -> str:
    ids = base_info(base)["ids"]
    for k in ("new", "old", "new_dec", "old_dec"):
        if k in ids and ids[k] != SAMPLE[k]:
            text = re.sub(rf'(?<![0-9a-fA-F]){SAMPLE[k]}(?![0-9a-fA-F])', ids[k], text)
    return text


class Run:
    """Bản sao log nền trong thư mục tạm, kèm các phép sửa."""

    def __init__(self, case, into=None):
        self.case = case
        self.base = case["base"]
        self.info = base_info(self.base)
        self.dir = into or Path(tempfile.mkdtemp(prefix="reest_br_"))
        shutil.copytree(base_dir(self.base), self.dir, dirs_exist_ok=True)
        self.inserted = None  # (func23, dòng code) của dòng đã chèn
        self.log = case["log"]
        if case.get("sub"):
            self.log = self.log.replace(*case["sub"])

    def path(self, role):
        return self.dir / self.info["files"].get(role, role)

    def lines(self, role):
        return self.path(role).read_text().splitlines()

    def write(self, role, ls):
        self.path(role).write_text("\n".join(ls) + "\n")

    def _gate(self, ls, gate, start=0):
        """Vị trí ngay sau dòng khớp gate (gate là regex hoặc danh sách regex khớp lần lượt)."""
        gates = [] if gate is None else ([gate] if isinstance(gate, str) else list(gate))
        i = start
        for g in gates:
            g = localize(g, self.base)
            while i < len(ls) and not re.search(g, ls[i]):
                i += 1
            if i >= len(ls):
                raise AssertionError(f"{self.base}: không thấy cổng /{g}/")
            i += 1
        return i

    def _find(self, ls, pattern, gate=None, start=0):
        for i in range(self._gate(ls, gate, start), len(ls)):
            if re.search(pattern, ls[i]):
                return i
        raise AssertionError(f"{self.base}: không thấy /{pattern}/" + (f" sau /{gate}/" if gate else ""))

    def made_line(self, like: str, dt: float, text=None):
        """Dòng của nhánh (từ PDF) với container/UTC/thời gian của dòng 'like' + dt."""
        m = RE_LINE.match(text or self.log)
        assert m, f"dòng PDF không đúng định dạng OAI: {text or self.log!r}"
        cont = like.split(" | ")[0]
        utc = like.split(" | ")[1].split(" ")[0]
        t = float(RE_MONO.search(like).group(1)) + dt
        if text is None:
            self.inserted = (m.group("func"), int(m.group("cl")))
        return f"{cont} | {utc} {t:.6f} {localize(m.group('rest'), self.base)}"

    # ---- phép sửa (tên dùng trong branches.py) ----
    def ADD(self, role, after, gate=None, before=False):
        ls = self.lines(role)
        i = self._find(ls, localize(after, self.base), gate)
        new = self.made_line(ls[i], -0.000001 if before else 0.000001)
        ls.insert(i if before else i + 1, new)
        self.write(role, ls)

    def SWAP(self, role, pattern, gate=None):
        ls = self.lines(role)
        i = self._find(ls, localize(pattern, self.base), gate)
        ls[i] = self.made_line(ls[i], 0.0)
        self.write(role, ls)

    def SWAPL(self, role, pattern, line, gate=None):
        ls = self.lines(role)
        i = self._find(ls, localize(pattern, self.base), gate)
        ls[i] = self.made_line(ls[i], 0.0, text=line)
        self.write(role, ls)

    def DEL(self, role, pattern, gate=None, count=1):
        ls = self.lines(role)
        pat = localize(pattern, self.base)
        if count == "all":
            i0 = self._gate(ls, gate)
            out = ls[:i0] + [ln for ln in ls[i0:] if not re.search(pat, ln)]
            assert len(out) < len(ls), f"{self.base}: không thấy /{pat}/"
            self.write(role, out)
            return
        start = 0
        for k in range(count):
            i = self._find(ls, pat, gate if k == 0 else None, start)
            del ls[i]
            start = i
        self.write(role, ls)

    def _block(self, ls, inner, gate, bare_root=None):
        """(đầu, cuối) của khối XER đầu tiên (sau gate) có dòng khớp inner. bare_root: khối XER in thẳng
        (<root> ... </root>, RRC/NGAP) thay cho khối ASN1 PRINT START..END."""
        start = None
        for i in range(self._gate(ls, gate), len(ls)):
            ln = ls[i].rstrip()
            if (bare_root and ln.endswith(f"<{bare_root}>")) or (not bare_root and "PRINT START" in ln):
                start = i
            elif start is not None and re.search(inner, ln):
                close = (lambda x: x.rstrip().endswith(f"</{bare_root}>")) if bare_root else (lambda x: "PRINT END" in x)
                end = next(j for j in range(i, len(ls)) if close(ls[j]))
                return start, end
        raise AssertionError(f"{self.base}: không thấy khối XER /{inner}/")

    def XER_DEL(self, role, inner, gate=None):
        """Xóa khối ASN1 PRINT START..END đầu tiên (sau gate) có dòng khớp inner."""
        ls = self.lines(role)
        a, b = self._block(ls, inner, gate)
        self.write(role, ls[:a] + ls[b + 1:])

    def XB_DEL(self, role, root, inner, gate=None):
        ls = self.lines(role)
        a, b = self._block(ls, inner, gate, root)
        self.write(role, ls[:a] + ls[b + 1:])

    def _sub(self, role, inner, old, new, gate, root=None):
        ls = self.lines(role)
        a, b = self._block(ls, inner, gate, root)
        blk = "\n".join(ls[a:b + 1])
        blk2 = re.sub(old, new, blk, count=1, flags=re.S)
        assert blk2 != blk, f"không đổi gì: /{old}/"
        self.write(role, ls[:a] + blk2.split("\n") + ls[b + 1:])

    def XER_SUB(self, role, inner, old, new, gate=None):
        """Sửa văn bản (regex old -> new) trong khối ASN1 PRINT START..END đầu tiên có dòng khớp inner."""
        self._sub(role, inner, old, new, gate)

    def XB_SUB(self, role, root, inner, old, new, gate=None):
        self._sub(role, inner, old, new, gate, root)

    def CUT(self, role, pattern, gate=None):
        """Node in log này dừng hẳn (assert) trước dòng khớp pattern: file log của nó kết thúc ở đó."""
        ls = self.lines(role)
        i = self._find(ls, localize(pattern, self.base), gate)
        self.write(role, ls[:i])

    def SHIFT(self, role, first, last, after):
        """Dời mọi dòng (mọi file) có thời gian trong [dòng first, dòng last] của role tới ngay sau dòng after."""
        ls = self.lines(role)
        t1 = float(RE_MONO.search(ls[self._find(ls, first)]).group(1))
        t2 = float(RE_MONO.search(ls[self._find(ls, last)]).group(1))
        ta = float(RE_MONO.search(ls[self._find(ls, after)]).group(1))
        delta = ta + 0.000002 - t1
        for p in self.dir.glob("*.log"):
            blocks = []
            for ln in p.read_text().splitlines():
                m = RE_MONO.search(ln)
                if m or not blocks:
                    t = float(m.group(1)) if m else -1.0
                    if m and t1 <= t <= t2:
                        ln = ln[:m.start(1)] + f"{t + delta:.6f}" + ln[m.end(1):]
                        t += delta
                    blocks.append((t, [ln]))
                else:
                    blocks[-1][1].append(ln)
            blocks.sort(key=lambda b: b[0])
            p.write_text("\n".join(x for _, b in blocks for x in b) + "\n")

    def HAVE(self, role=None):
        """Dòng thật của nhánh đã có trong log nền (cùng lệnh LOG: hàm:dòng)."""
        if self.case.get("xer"):
            root, kind, proc = self.case["xer"]
            roles = [role] if role else ["CU", "UP", "DU", "DUO"]
            for r in roles:
                ls = self.lines(r)
                for i, ln in enumerate(ls):
                    if ln.rstrip().endswith(f"<{root}>"):
                        blk = " ".join(ls[i:i + 4])
                        if f"<{kind}>" in blk and f"<procedureCode>{proc}</procedureCode>" in blk:
                            return
            raise AssertionError(f"{self.base}: không có XER {root} {kind} proc {proc}")
        m = RE_LINE.match(self.log)
        key = f"({m.group('func')}:{m.group('cl')})"
        roles = [role] if role else ["CU", "UP", "DU", "DUO"]
        for r in roles:
            if self.path(r).exists() and key in self.path(r).read_text():
                self.inserted = (m.group("func"), int(m.group("cl")))
                return
        raise AssertionError(f"{self.base}: không có dòng {key}")

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def cites(res, inserted) -> bool:
    if inserted is None:
        return True
    func, cl = inserted
    return any(e.rec.func == func and e.rec.code_line == cl for e in res.evidence)


class TestBranches(unittest.TestCase):
    maxDiff = None

    def check(self, case):
        run = Run(case)
        self.addCleanup(run.cleanup)
        for op in case["edit"]:
            getattr(run, op[0])(*op[1:])
        az = analyze(run.dir)
        info = run.info
        exp = case["expect"]
        mid = case.get("at") or case["id"]
        if exp == "NOREEST":
            self.assertTrue(az.sessions, "không có phiên")
            s = az.sessions[0]
            self.assertIsNone(s.anchor, s.outcome_reason)
            self.assertIn(s.outcome, (ro.Outcome.NO_REEST, ro.Outcome.INCOMPLETE), s.outcome_reason)
            return
        self.assertEqual(len(az.sessions), 1, "số phiên")
        s = az.sessions[0]
        r = s.by_id[mid]
        why = f"#{mid} {r.status.name}: {r.reason} | phiên {s.outcome.name}: {s.outcome_reason}"
        if exp == "OK":
            self.assertIn(r.status, OK_ST, why)
            self.assertEqual(s.outcome, info["outcome"], why)
            self.assertTrue(cites(r, run.inserted), f"tool không dùng dòng {run.inserted} | {why}")
        elif exp in ("STOP", "DROP"):
            self.assertEqual(r.status, FS.BLOCKED, why)
            self.assertTrue(cites(r, run.inserted), f"tool không chỉ ra dòng lỗi {run.inserted} | {why}")
            self.assertEqual(s.outcome, ro.Outcome.DROPPED if exp == "DROP" else ro.Outcome.FAILED, why)
        elif exp == "MISS":
            self.assertEqual(r.status, FS.BLOCKED, why)
        elif exp == "FB":
            self.assertEqual(r.status, FS.FALLBACK, why)
            self.assertTrue(cites(r, run.inserted), f"tool không chỉ ra dòng fallback {run.inserted} | {why}")
        elif exp == "WARN":
            self.assertEqual(r.status, FS.WARN, why)
            self.assertTrue(cites(r, run.inserted), f"tool không chỉ ra dòng cảnh báo {run.inserted} | {why}")
        elif exp == "RETRY":
            self.assertIn(r.status, OK_ST, why)
            self.assertEqual(s.outcome, info["outcome"], why)
        elif exp == "IGNORE":
            self.assertEqual(r.status, info["status"][mid], why)
            self.assertEqual(s.outcome, info["outcome"], why)
        elif exp == "SKIP":
            self.assertEqual(r.status, FS.SKIPPED, why)
        elif exp == "HALT":
            self.assertEqual(r.status, FS.INCOMPLETE, why)
        else:
            self.fail(f"expect lạ: {exp}")

    def test_branches(self):
        for case in BRANCHES:
            with self.subTest(f"#{case['id']}.{case['n']} {case['label']}"):
                self.check(case)


class TestBranchTable(unittest.TestCase):
    def test_every_branch_of_pdf(self):
        """Đủ 58 bản tin; mỗi bản tin đánh số nhánh liên tục từ 0 như trong PDF."""
        ids = sorted({c["id"] for c in BRANCHES})
        self.assertEqual(ids, list(range(1, 59)))
        for mid in ids:
            ns = [c["n"] for c in BRANCHES if c["id"] == mid]
            self.assertEqual(ns, list(range(len(ns))), f"#{mid}")

    @unittest.skipUnless(oai_src.OAI.exists(), "cần checkout OAI ở lab/upstream/openairinterface5g")
    def test_log_format(self):
        """Mỗi dòng log của nhánh khớp chuỗi định dạng của đúng lệnh LOG ở file:dòng ghi kèm."""
        for c in BRANCHES:
            if not c["src"]:
                continue
            with self.subTest(f"#{c['id']}.{c['n']} {c['src']}"):
                rel, ln = c["src"].rsplit(":", 1)
                site = oai_src.site_at(rel, int(ln))
                if site is None:
                    # lệnh LOG nằm trong macro (RETURN_IF_INVALID_ASSOC_ID): dòng gọi macro, LOG ở file .h
                    call = (oai_src.OAI / rel).read_text().splitlines()[int(ln) - 1]
                    macro = re.search(r'\b([A-Z_]{6,})\s*\(', call)
                    self.assertIsNotNone(macro, f"không có lệnh LOG ở {c['src']}")
                    defs = [s for s in oai_src.oai().sites
                            if re.search(rf'#\s*define\s+{macro.group(1)}\b', oai_src.oai().files[s[0]])
                            and s[0].endswith(".h")]
                    self.assertTrue(defs, f"không có lệnh LOG ở {c['src']}")
                    site = defs[0]
                if c.get("xer"):
                    continue
                m = RE_LINE.match(c["log"])
                self.assertIsNotNone(m, c["log"])
                self.assertEqual(int(m.group("cl")), int(ln))
                # PDF bỏ khoảng trắng cuối dòng: so khớp định dạng không tính khoảng trắng cuối
                rx = oai_src.fmt_to_regex(site[4].rstrip("\n").rstrip(" "))
                self.assertRegex(m.group("msg"), rx, f"định dạng {site[4]!r}")


class TestRntiLeadingZero(unittest.TestCase):
    def test_new_rnti_with_leading_zero(self):
        """RNTI mới 0b66: phần lớn dòng in "%04x" (0b66) nhưng DU_send_UL_NR_RRC_MESSAGE in "%x" (b66,
        f1ap_du_rrc_message_transfer.c:78). Lab 20261204T082810Z (RNTI 085a): tool từng FAILED oan ở #33."""
        src = base_dir("same_cell")
        dst = Path(tempfile.mkdtemp(prefix="reest_rnti0_"))
        try:
            for f in src.iterdir():
                t = f.read_text(errors="replace")
                t = t.replace(f"UE RNTI {SAMPLE['new']} in SRB", "UE RNTI b66 in SRB")
                t = t.replace(SAMPLE["new"], "0b66")
                t = re.sub(rf"\b{SAMPLE['new_dec']}\b", str(0x0b66), t)
                (dst / f.name).write_text(t)
            want = analyze(src).sessions[0]
            got = analyze(dst).sessions[0]
            self.assertEqual(got.ctx.new_rnti, 0x0b66)
            self.assertEqual(got.outcome, want.outcome, got.outcome_reason)
            self.assertEqual([r.status for r in got.results], [r.status for r in want.results])
        finally:
            shutil.rmtree(dst, ignore_errors=True)


class TestE1ResponsesBackToBack(unittest.TestCase):
    def test_second_response_sent_before_first_is_decoded(self):
        """CU-UP gửi hai BearerContextModificationResponse cách nhau 13 µs, trước khi CU-CP decode bản đầu
        (lab 20261204T094230Z-sc-crossfade): #43 vẫn phải tìm được bản decode của Response đầu."""
        src = base_dir("cell_change")
        want = analyze(src).sessions[0]
        send = next(e.rec for r in want.results if r.msg_def.msg_id == 43 for e in r.evidence
                    if "e1apCUUP_send_BEARER_CONTEXT_MODIFICATION_RESPONSE" in e.rec.raw)
        dst = Path(tempfile.mkdtemp(prefix="reest_e1x2_"))
        try:
            for f in src.iterdir():
                ls = f.read_text(errors="replace").splitlines(keepends=True)
                if f.name == "cuup.log":
                    i = next(k for k, l in enumerate(ls) if f"{send.mono:.6f}" in l and "BEARER_CONTEXT_MODIFICATION_RESPONSE" in l)
                    ls.insert(i + 1, ls[i].replace(f"{send.mono:.6f}", f"{send.mono + 0.000013:.6f}"))
                (dst / f.name).write_text("".join(ls))
            got = analyze(dst).sessions[0]
            st = {r.msg_def.msg_id: r.status for r in got.results}
            self.assertEqual(st[43], FS.SUCCESS, got.outcome_reason)
            self.assertEqual(got.outcome, want.outcome, got.outcome_reason)
        finally:
            shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
