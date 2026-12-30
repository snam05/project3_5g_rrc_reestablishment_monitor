"""Đối chiếu bộ phân tích gNB với ue.log, chỉ in trên terminal. Không cần Docker."""

import argparse
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

import reest_oai as ro
from run_info import EXCLUDED, parse_params, read, run_status
from ue_validator import Attempt, Trace, read_ue


RUNS = Path(__file__).resolve().parents[2] / "lab" / "runs"
VERDICTS = ("MATCH", "PARTIAL", "PEER_DIFFERENCE", "REVIEW", "MISMATCH", "INCONCLUSIVE")


@dataclass
class Result:
    gnb: str
    ue: str = "–"
    verdict: str = "INCONCLUSIVE"
    reason: str = ""
    session: Optional[int] = None
    ids: str = ""
    evidence: list[tuple[float, str, str]] = field(default_factory=list)
    checks: list[tuple[str, bool]] = field(default_factory=list)
    paired: bool = False

    def conclude(self, verdict, reason):
        self.verdict, self.reason = verdict, reason
        return self

    def cite(self, record):
        if record is not None:
            t = record.mono if isinstance(record, ro.LogRecord) else record.t
            if t is not None:
                self.evidence.append((t, record.where, record.msg.strip()))

    def check(self, name, condition):
        self.checks.append((name, condition))

    def order(self, name, start, end):
        if start is None or end is None:
            return
        self.check(f"{name} ({(end - start) * 1000:+.3f} ms)", end >= start - ro.TOL)


def gnb_evidence(s):
    """Bằng chứng do parser sử dụng, kể cả bản tin cuối của nhánh bị chặn."""
    c = s.ctx
    result = Result(s.outcome.value, session=s.session_id, ids=f"{ro.hx(c.old_rnti)} → {ro.hx(c.new_rnti)}")
    for h in (s.ul_fail, s.anchor):
        if h:
            result.cite(h.rec)
    if s.outcome == ro.Outcome.RRC_CONFIRMED:
        for _, hit in s.context_notes:
            result.cite(hit.rec)
    if s.blocked_at:
        result.gnb += f" #{s.blocked_at.msg_def.msg_id}"
        for ev in s.blocked_at.evidence:
            result.cite(ev.rec)
    for i, role in ((4, "RECV"), (17, "SEND"), (30, "SEND"), (32, "RECV"), (49, "SEND"), (50, "RECV")):
        records = s.r(i).ev(role)
        if records:
            result.cite(records[0].rec)
    for r in s.results:
        for ev in r.evidence:
            if ev.rec.mono in (c.t("t_rrc"), c.t("t_cfg"), c.t("t_setup"), c.t("t_drb")):
                result.cite(ev.rec)
    return result


def check_pair(r: Result, s, a: Attempt):
    """Đối chiếu định danh và thứ tự trên CLOCK_MONOTONIC chung của lab."""
    e, c = a.events, s.ctx
    req = c.t("t_req")
    if a.start.rnti is not None:
        r.paired = a.start.rnti == c.old_rnti
        r.check("C-RNTI cũ", r.paired)
    if req is None:
        return
    cause = re.search(r"cause=(\w+)", a.start.msg)
    if cause and c.cause:
        r.check("Nguyên nhân RRC", cause[1].lower() == re.sub(r"\W+", "", c.cause).lower())
    if "sync" in e and c.pci_new is not None:
        r.check(f"PCI đích UE {e['sync'].value}, gNB {c.pci_new}", e["sync"].value == c.pci_new)
    for key in ("receive", "complete", "reconfig", "cfg", "fallback", "setup"):
        if key in e and e[key].rnti is not None:
            r.check(f"RNTI mới ở {key}", e[key].rnti == c.new_rnti)
    if "drb" in e and c.drbs_reest:
        r.check(f"DRB {e['drb'].value}", e["drb"].value in c.drbs_reest)

    def t(key):
        return e[key].t if key in e else None

    r.order("UE bắt đầu → CU-CP nhận Request", a.start.t, req)
    r.order("UE tạo Request → CU-CP nhận", t("request"), req)
    r.order("UE phát Msg3 → DU nhận", t("msg3"), s.rt(4, "RECV"))
    if a.response:
        r.order("CU-CP nhận Request → UE nhận phản hồi", req, a.response.t)
        r.order("DU tạo Msg4 → UE nhận", s.rt(17 if "fallback" in e else 30, "SEND"), a.response.t)
    r.order("UE nhận Setup → tạo SetupComplete", t("fallback"), t("setup"))
    r.order("UE tạo SetupComplete → CU-CP nhận", t("setup"), c.t("t_setup"))
    r.order("UE nhận Reestablishment → tạo Complete", t("receive"), t("complete"))
    r.order("UE tạo Complete → DU nhận", t("complete"), s.rt(32, "RECV"))
    r.order("UE tạo Complete → CU-CP nhận", t("complete"), c.t("t_rrc"))
    r.order("DU gửi Reconfiguration → UE xử lý", s.rt(49, "SEND"), t("reconfig"))
    r.order("CU-CP nhận Complete → UE tạo CFG Complete", c.t("t_rrc"), t("cfg"))
    r.order("UE xử lý Reconfiguration → tạo CFG Complete", t("reconfig"), t("cfg"))
    r.order("UE tạo CFG Complete → DU nhận", t("cfg"), s.rt(50, "RECV"))
    r.order("UE tạo CFG Complete → CU-CP nhận", t("cfg"), c.t("t_cfg"))


def later_receipt(s, a: Attempt):
    """Tìm bằng chứng trực tiếp ngoài nhánh parser đã dừng, không sửa kết quả của parser."""
    for key, name, mark in (("cfg", "RRCReconfigurationComplete", "t_cfg"),
                            ("complete", "RRCReestablishmentComplete", "t_rrc"),
                            ("setup", "RRCSetupComplete", "t_setup")):
        if key not in a.events or s.ctx.t(mark) is not None:
            continue
        hit = s.find(ro.Source.CUCP, rf"RNTI {ro.rx_hex(s.ctx.new_rnti)}\) Received {name}\b",
                     a.events[key].t - ro.TOL, a.end)
        if hit:
            return hit.rec
    return None


def compare(s, a: Attempt) -> Result:
    r = gnb_evidence(s)
    r.ue = a.outcome
    r.cite(a.start)
    for event in a.events.values():
        r.cite(event)
    e, out = a.events, s.outcome
    rrc_complete = out in (ro.Outcome.SUCCESS, ro.Outcome.E1_LATE, ro.Outcome.RRC_CONFIRMED)
    check_pair(r, s, a)
    failed = [label for label, ok in r.checks if not ok]
    if failed:
        return r.conclude("MISMATCH", "Sai định danh hoặc thứ tự " + ", ".join(failed))
    if a.start.rnti is None:
        return r.conclude("INCONCLUSIVE", "Thiếu C-RNTI cũ ở UE.")
    if not s.anchor:
        if "T311" in e and "request" not in e and not a.response:
            return r.conclude("MATCH", "UE hết T311 trước Request, CU-CP không nhận Request.")
        if a.outcome == "RA_FAILED_NO_MSG3":
            return r.conclude("MATCH", "UE hết cửa sổ nhận RAR và báo RA failed. Chưa thấy Msg3 ở UE hay Request ở CU-CP.")
        if a.response:
            return r.conclude("REVIEW", "UE có phản hồi RRC nhưng chưa tìm thấy Request ở CU-CP.")
        if "msg3" in e:
            return r.conclude("PEER_DIFFERENCE", "UE đã phát Msg3, CU-CP chưa thấy Request tương ứng.")
        return r.conclude("INCONCLUSIVE", "Chưa đủ bằng chứng giải thích việc thiếu Request.")

    if "T311" in e or ("receive" in e and "fallback" in e):
        return r.conclude("MISMATCH", "Chuỗi sự kiện UE mâu thuẫn với Request hoặc nhánh gNB.")
    if "T301" in e:
        if rrc_complete or out == ro.Outcome.FALLBACK_RRCSETUP:
            return r.conclude("MISMATCH", "UE hết T301 nhưng gNB báo đã hoàn thành RRC.")
        if s.blocked_at and s.blocked_at.msg_def.msg_id in (17, 30) and not a.response:
            return r.conclude("MATCH", "DU không hoàn thành Msg4, UE hết T301.")
        return r.conclude("PARTIAL", "UE hết T301, chưa kiểm chứng được bước gNB bị chặn.")
    if a.response and ("fallback" in e) != (s.mode == "fallback"):
        if s.mode == "fallback" or rrc_complete:
            return r.conclude("MISMATCH", "UE và CU-CP đi theo hai nhánh RRC khác nhau.")
        return r.conclude("REVIEW", "UE nhận fallback, parser dừng trước khi nhận ra nhánh này.")

    if rrc_complete or out == ro.Outcome.FALLBACK_RRCSETUP:
        required = ("fallback", "setup") if s.mode == "fallback" else ("receive", "complete", "cfg")
        missing = [key for key in required if key not in e or e[key].rnti is None]
        if missing:
            return r.conclude("INCONCLUSIVE", "Thiếu mốc UE hoặc RNTI ở " + ", ".join(missing))
        if s.mode == "fallback":
            return r.conclude("MATCH", "UE nhận fallback và tạo SetupComplete, CU-CP đã nhận.")
        if out == ro.Outcome.E1_LATE:
            return r.conclude("PARTIAL", "Khớp phần RRC. UE không quan sát được độ trễ E1.")
        if out == ro.Outcome.RRC_CONFIRMED:
            return r.conclude("PARTIAL", "Khớp hai Complete ở UE và CU-CP. Thiếu log nội bộ gNB.")
        if "drb" not in e:
            return r.conclude("PARTIAL", "Khớp phần RRC, thiếu bằng chứng UE tái lập DRB.")
        return r.conclude("MATCH", "Khớp chuỗi RRC và DRB phía UE.")

    receipt = later_receipt(s, a)
    if receipt:
        r.cite(receipt)
        return r.conclude("REVIEW", "CU-CP đã nhận Complete sau bước parser dừng. Kiểm tra bằng chứng trung gian.")
    blocked = s.blocked_at.msg_def.msg_id if s.blocked_at else None
    if blocked in (17, 30) and a.response:
        return r.conclude("PEER_DIFFERENCE", "UE đã nhận Msg4, DU chưa xác nhận thành công.")
    for key, ids, name in (("complete", (32, 33, 34), "ReestablishmentComplete"),
                           ("cfg", (50, 51, 52), "ReconfigurationComplete"),
                           ("setup", (18, 19, 20), "SetupComplete")):
        if key in e and blocked in ids:
            return r.conclude("PEER_DIFFERENCE", f"UE tạo {name}, chưa thấy gNB nhận đủ bản tin.")
    if s.ctx.t("t_cfg") and "cfg" in e:
        return r.conclude("PARTIAL", "Khớp CFG. UE không xác minh được đường truyền nội bộ gNB.")
    return r.conclude("PARTIAL", "Ghép được Request, chưa xác minh được nguyên nhân dừng tại gNB.")


def no_request(az, trace: Trace) -> Result:
    """Phân biệt UE im lặng với tự hồi bằng RA cùng C-RNTI."""
    status = run_status({}, az)
    r = Result(status, "NO_ATTEMPT")
    if status == "INCOMPLETE" or trace.first is None or trace.last == trace.first:
        return r.conclude("INCONCLUSIVE", "Log thiếu hoặc quá ngắn.")
    if not az.self_recoveries:
        return r.conclude("PARTIAL", "Hai log không thấy re-establishment. UE không xác nhận được UL failure ở DU.")

    # Mỗi RA thành công ở UE chỉ xác nhận tối đa một đợt ở DU.
    available = list(trace.ra)
    linked = 0
    for failure in az.ul_failure_bursts():
        rnti = int(failure.g(1), 16)
        done = next((rec for rec in az.sorted_records(failure.rec.source)[0]
                     if rec.mono > failure.t and re.search(rf"RA with C-RNTI {ro.rx_hex(rnti)} complete", rec.msg)), None)
        if not done:
            continue
        r.cite(failure.rec)
        r.cite(done)
        success = next((ev for ev in available if ev.rnti == rnti and
                        done.mono - ro.TOL <= ev.t <= done.mono + ro.WAIT), None)
        if success:
            available.remove(success)
            linked += 1
            r.cite(success)
    r.ue = f"RA_OK {linked}/{az.self_recoveries}"
    if linked == az.self_recoveries:
        return r.conclude("MATCH", "UE xác nhận RA cùng C-RNTI, không khởi tạo re-establishment.")
    return r.conclude("INCONCLUSIVE", "Chưa ghép đủ bằng chứng RA tự hồi.")


def check_no_attempt(s, trace: Trace, r: Result):
    """Mất UL nhưng không có lần thử RRC tương ứng trong lab một UE."""
    t = s.t_ref
    if trace.first is None or trace.first > t or s.outcome != ro.Outcome.NO_REEST:
        return
    end = min(s.t_end, t + ro.NO_REEST_WAIT)
    setup = s.find(ro.Source.CUCP, r'Received RRCSetupRequest on UL-CCCH-Message \(UE rnti \w+\)', t, end)
    if not setup:
        # DU có thể báo mất UL của RNTI mới ngay sau khi UE tạo Complete. Không ghép lại
        # lần thử trước hay tính mẫu trạng thái này thành một lần thử mới.
        last = trace.last_connected.get(s.ctx.old_rnti)
        if not last or not t + ro.NO_REEST_WAIT <= last.t < s.t_end:
            return
        prev = next((a for a in trace.attempts if a.response and a.response.rnti == s.ctx.old_rnti
                     and a.response.t <= t and last.t < a.end), None)
        if prev and not any(t <= e.t <= last.t for e in trace.unpaired):
            r.cite(prev.response)
            r.cite(last)
            r.ue = "NO_NEW_ATTEMPT"
            r.conclude("PARTIAL", f"Sau UL failure {last.t - t:.1f} s, UE vẫn ghi CONNECTED với RNTI "
                       "của phản hồi trước. Không thấy lần khởi tạo mới. Chưa xác nhận phục hồi dữ liệu.")
        return
    idle = [e for e in trace.idle if t <= e.t <= setup.t]
    if len(idle) != 1 or idle[0].rnti != s.ctx.old_rnti:
        return
    fresh = next((e for e in trace.fresh if idle[0].t < e.t <= setup.t + ro.TOL), None)
    if not fresh or setup.t - fresh.t > ro.WAIT:
        return
    if any(t - ro.TOL <= e.t <= setup.t for e in trace.unpaired) or any(
            t - ro.TOL <= a.start.t <= setup.t for a in trace.attempts):
        return
    for ev in (idle[0], fresh, setup.rec):
        r.cite(ev)
    r.ue = "IDLE_THEN_SETUP"
    r.conclude("MATCH", "UE cùng C-RNTI về IDLE rồi tạo SetupRequest mới, CU-CP nhận SetupRequest. "
               "Không thấy UE khởi tạo re-establishment trong khoảng này.")


def correlate(az, trace: Trace) -> list[Result]:
    """Ưu tiên Request có định danh, sau đó mới ghép đợt UL failure không có Request."""
    remaining = list(trace.attempts)
    results = {}
    for s in sorted(az.sessions, key=lambda s: (s.anchor is None, s.t_ref)):
        t = s.t_ref
        if s.anchor:
            candidates = [a for a in remaining if a.start.t - ro.TOL <= t < a.end
                          and t - a.start.t <= ro.UL_FAIL_LOOKBACK]
            # RNTI sai cũng cần được báo. Chỉ so cặp sai nếu có cùng RNTI mới hoặc
            # mốc Request duy nhất trong cửa sổ của UE này.
            candidates = [a for a in candidates if a.start.rnti == s.ctx.old_rnti or
                          (a.response and a.response.rnti == s.ctx.new_rnti) or
                          ("request" in a.events and a.events["request"].t <= t + ro.TOL)]
        else:
            candidates = [a for a in remaining if a.start.rnti == s.ctx.old_rnti and
                          abs(a.start.t - t) <= ro.NO_REEST_WAIT and t < a.end and a.start.t < s.t_end]
        if len(candidates) == 1:
            a = candidates[0]
            remaining.remove(a)
            result = compare(s, a)
        else:
            result = gnb_evidence(s)
            result.reason = ("Nhiều lần thử có thể khớp." if candidates else
                             "Không tìm được lần khởi tạo tương ứng trong log UE.")
            if not candidates and s.anchor is None:
                check_no_attempt(s, trace, result)
        if s.blocked_at and s.blocked_at.reason and result.verdict != "MATCH":
            result.reason += " " + s.blocked_at.reason
        results[s.session_id] = result

    rows = [results[s.session_id] for s in az.sessions]
    for a in remaining:
        r = Result("NO_SESSION", a.outcome, ids=ro.hx(a.start.rnti))
        r.cite(a.start)
        for event in a.events.values():
            r.cite(event)
        if a.response:
            r.conclude("REVIEW", "UE nhận phản hồi nhưng parser gNB không mở phiên tương ứng.")
        elif a.outcome == "RA_FAILED_NO_MSG3":
            r.conclude("PARTIAL", "UE đã mã hóa Request nhưng hết cửa sổ nhận RAR và báo RA failed. "
                       "Chưa thấy UE phát Msg3 trong lần thử này.")
        elif "T311" in a.events and "request" not in a.events:
            r.conclude("PARTIAL", "UE hết T311 trước Request, gNB có thể không mở phiên.")
        elif "msg3" in a.events:
            r.conclude("PEER_DIFFERENCE", "UE phát Msg3 nhưng gNB không có phiên tương ứng.")
        else:
            r.reason = "UE khởi tạo nhưng không đủ bằng chứng ghép với gNB."
        rows.append(r)
    if trace.unpaired:
        r = Result("–", "MISSING_START", reason="Có sự kiện UE thiếu dòng khởi tạo. Không tự ghép.")
        for event in trace.unpaired:
            r.cite(event)
        rows.append(r)
    return rows or [no_request(az, trace)]


@dataclass
class Run:
    name: str
    status: str
    rows: list[Result]
    attempts: int = 0
    requests: int = 0
    paired: int = 0


def validate_run(d: Path) -> Run:
    """Mỗi lần gọi chạy lại cả hai bộ đọc từ đầu. Không dùng kết quả web hay báo cáo cũ."""
    def skip(status, reason):
        return Run(d.name, status, [Result(status, reason=reason)])

    p = parse_params(read(d / "params.txt"))
    status = run_status(p)
    if status in ("CAPTURING", "PREFLIGHT_FAILED"):
        return skip(status, "Lượt đang chạy hoặc chưa gây sự cố.")
    if d.name.endswith("-baseline"):
        return skip("BASELINE", "Lượt nền không gây sự cố.")
    try:
        paths = ro.resolve_paths(SimpleNamespace(run_dir=str(d), du=None, du2=None, cucp=None, cuup=None))
    except SystemExit as exc:
        return skip("UNSUPPORTED" if (d / "gnb.log").exists() else "MISSING_LOG", str(exc))

    az = ro.ReestablishmentFlowAnalyzer(paths)
    az.run_analysis()
    status = run_status(p, az)
    trace = read_ue(d / "ue.log") if (d / "ue.log").is_file() else Trace()
    rows = correlate(az, trace)
    if trace.first is None and status not in EXCLUDED:
        status = "MISSING_LOG"
    if status in EXCLUDED:
        for r in rows:
            reason = "Thiếu ue.log hoặc log UE không có timestamp hợp lệ." if status == "MISSING_LOG" else status
            r.conclude("INCONCLUSIVE", f"{reason} Lượt bị loại khỏi thống kê.")
    requests = [s for s in az.sessions if s.anchor]
    by_id = {r.session: r for r in rows}
    paired = sum(by_id[s.session_id].paired for s in requests)
    return Run(d.name, status, rows, len(trace.attempts), len(requests), paired)


def print_run(run, verbose, issues):
    for r in run.rows:
        if issues and (r.verdict == "MATCH" or
                       (r.verdict == "PARTIAL" and r.gnb in ("NO_UL_FAILURE", "E1_LATE"))):
            continue
        sid = f"phiên {r.session}" if r.session else "–"
        print(f"{run.name}  {sid}  {r.ids}  gNB={r.gnb}  UE={r.ue}  [{r.verdict}]")
        if verbose or r.verdict != "MATCH":
            print(f"  {r.reason}")
        if verbose:
            for name, ok in r.checks:
                print(f"  [{'OK' if ok else 'SAI'}] {name}")
            for t, where, msg in sorted(set(r.evidence)):
                print(f"  {t:14.6f}  {where:<18} {msg}")
            print()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, prog="lab.sh validate")
    parser.add_argument("run", nargs="?", help="tên hoặc đường dẫn một lượt, bỏ trống để quét tất cả")
    parser.add_argument("--runs", type=Path, default=RUNS, help="thư mục chứa các lượt, mặc định lab/runs")
    parser.add_argument("--issues", action="store_true", help="chỉ hiện sai lệch, lượt thiếu dữ liệu và lỗi cần xem")
    parser.add_argument("--verbose", "-v", action="store_true", help="in các phép kiểm và dòng log gốc")
    args = parser.parse_args(argv)
    if args.run:
        path = Path(args.run)
        if len(path.parts) == 1 and not path.is_absolute() and not args.run.startswith("./"):
            path = args.runs / path
        if not path.is_dir():
            parser.error(f"không thấy lượt {path}")
        dirs = [path]
    else:
        if not args.runs.is_dir():
            parser.error(f"không thấy {args.runs}")
        dirs = sorted(p for p in args.runs.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
    if not dirs:
        parser.error("không có lượt để kiểm tra")

    totals = Counter()
    by_outcome = {}
    excluded = Counter()
    attempts = requests = paired = 0
    for d in dirs:
        try:
            run = validate_run(d)
        except Exception as exc:
            run = Run(d.name, "ANALYSIS_ERROR", [Result("ANALYSIS_ERROR", reason=f"{type(exc).__name__}: {exc}")])
        print_run(run, args.verbose or bool(args.run), args.issues)
        if run.status in EXCLUDED:
            excluded[run.status] += 1
            continue
        totals.update(r.verdict for r in run.rows)
        for r in run.rows:
            if r.session is not None:
                by_outcome.setdefault(r.gnb.split()[0], Counter())[r.verdict] += 1
        attempts += run.attempts
        requests += run.requests
        paired += run.paired

    sessions = sum(sum(group.values()) for group in by_outcome.values())
    print(f"\nĐã quét {len(dirs)} lượt, đối chiếu {len(dirs) - sum(excluded.values())} lượt, "
          f"{sessions} phiên gNB, {attempts} lần UE khởi tạo.")
    if excluded:
        print("Loại khỏi thống kê  " + "  ".join(f"{k}={v}" for k, v in sorted(excluded.items())))
    print(f"Ghép Request với UE theo thời gian và C-RNTI cũ  {paired}/{requests}" if requests else "Không có Request.")
    if by_outcome:
        print(f"{'Kết luận gNB':23} {'Phiên':>5}    Đối chiếu với UE")
        for k, group in sorted(by_outcome.items()):
            print(f"{k:23} {sum(group.values()):5}    " + "  ".join(f"{v}={group[v]}" for v in VERDICTS if group[v]))
    print(f"Tổng {sum(totals.values())} dòng, gồm cả lượt không có phiên gNB và lần UE chưa ghép")
    print("  ".join(f"{v}={totals[v]}" for v in VERDICTS))
    print("MATCH chỉ xét mốc quan sát được từ UE. E1 và thời điểm giao dữ liệu tại CU-UP cần log gNB.")
    return int(bool(totals["MISMATCH"] or excluded["ANALYSIS_ERROR"]))


if __name__ == "__main__":
    sys.exit(main())
