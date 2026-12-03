"""Cắt một thư mục run thật thành fixture nhỏ cho test.

Giữ mọi dòng (kể cả XER) trong cửa sổ [mốc đầu (UL failure hoặc t_req) - 16 s, bằng chứng cuối + 3 s] của phiên đầu
tiên; phiên không có request thì giữ tới UL failure + NO_REEST_WAIT + 3 s. Tool không đọc ue.log, core.log; fixture vẫn
giữ chúng làm đáp án cho test (ue.log bỏ các dòng lặp theo từng frame: rrc_nrue, PBCH, đo SSB).

    python3 tools/reest_oai/tests/make_fixture.py lab/runs/<run> tools/reest_oai/tests/fixtures/<tên>
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reest_oai as ro  # noqa: E402

UE_NOISE = re.compile(r'\((pbch_process|nr_rrc_handle_meas_indi|nr_ue_rrc_timer_trigger):|'
                      r'Error decoding PBCH|synch Failed|Received NRRRC_FRAME_PROCESS|RRC Status|'
                      r'RRC frame advances|Got new frame information|Received NR_RRC_MAC_(MEAS_DATA|SYNC)_IND')
RE_MONO = re.compile(r'Z (\d+\.\d{6}) \[')


def main():
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    paths = ro.resolve_paths(type("A", (), dict(run_dir=str(src), du=None, du2=None, cucp=None, cuup=None))())
    az = ro.ReestablishmentFlowAnalyzer(paths)
    az.run_analysis()
    s = az.sessions[0]
    lo = min(s.ctx.marks.values()) - 16.0
    seen = [e.rec.mono for r in s.results for e in r.evidence if e.rec.mono is not None]
    hi = max(list(s.ctx.marks.values()) + seen) + 3.0
    if s.anchor is None:
        hi = max(hi, s.ctx.t("t_ul_fail") + ro.NO_REEST_WAIT + 3.0)
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("ue.log", "du.log", "du2.log", "cucp.log", "cuup.log", "core.log", "params.txt"):
        p = src / name
        if not p.exists():
            continue
        out, keep = [], False
        for line in p.read_text(errors="replace").splitlines():
            if name in ("core.log", "params.txt"):
                out.append(line)
                continue
            m = RE_MONO.search(line)
            if m:
                t = float(m.group(1))
                keep = lo <= t <= hi and not (name == "ue.log" and UE_NOISE.search(line))
            if keep:
                out.append(line)
        (dst / name).write_text("\n".join(out) + "\n")
        print(f"{name}: {len(out)} dòng")


if __name__ == "__main__":
    main()
