"""Cắt một run thật (lab/runs/<run>) thành bộ log nền nhỏ cho test.

Chỉ giữ log gNB (du.log, du2.log, cucp.log, cuup.log), trong cửa sổ [mốc đầu của phiên − 16 s, bằng chứng cuối + 3 s].
Dòng XER (không có cột thời gian) đi theo dòng có thời gian đứng trước nó.

    python3 tools/reest_oai/tests/cut_fixture.py lab/runs/<run> tools/reest_oai/tests/fixtures/<tên> [giây thêm]

"giây thêm" kéo dài cuối cửa sổ (ví dụ no_reest: giữ tới lúc DU hết timer UL failure, ~66 s sau UL failure).
"""

import contextlib
import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reest_oai as ro  # noqa: E402

RE_MONO = re.compile(r'Z (\d+\.\d{6}) \[')


def main():
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    paths = ro.resolve_paths(type("A", (), dict(run_dir=str(src), du=None, du2=None, cucp=None, cuup=None))())
    with contextlib.redirect_stdout(io.StringIO()):
        az = ro.ReestablishmentFlowAnalyzer(paths)
        az.run_analysis()
    s = az.sessions[0]
    lo = min(s.ctx.marks.values()) - 16.0
    seen = [e.rec.mono for r in s.results for e in r.evidence if e.rec.mono is not None]
    hi = max(list(s.ctx.marks.values()) + seen) + 3.0 + (float(sys.argv[3]) if len(sys.argv) > 3 else 0.0)
    if s.anchor is None:
        hi = max(hi, s.ctx.t("t_ul_fail") + ro.NO_REEST_WAIT + 3.0)
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("du.log", "du2.log", "cucp.log", "cuup.log"):
        p = src / name
        if not p.exists():
            continue
        out, keep = [], False
        for line in p.read_text(errors="replace").splitlines():
            m = RE_MONO.search(line)
            if m:
                keep = lo <= float(m.group(1)) <= hi
            if keep:
                out.append(line)
        (dst / name).write_text("\n".join(out) + "\n")
        print(f"{dst.name}/{name}: {len(out)} dòng")


if __name__ == "__main__":
    main()
