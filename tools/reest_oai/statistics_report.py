"""Phân tích lại các lượt split bằng cùng phiên bản parser, không sửa log gốc."""

import argparse
import csv
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import reest_oai as ro
from run_info import EXCLUDED, cpu_set, fade_dir, parse_params, ping_stats, read, run_status

RUNS = Path(__file__).resolve().parents[2] / "lab" / "runs"
METRICS = ("ul_fail_to_req_ms", "rrc_ms", "cfg_recovery_ms", "drb_rx_ms", "drb_recovery_ms")
STEP_FIELDS = [f"step_{s.step_id:02d}_span_ms" for s in ro.create_business_steps()]
MESSAGE_FIELDS = [f"msg_{m.msg_id:02d}_from_req_ms" for m in ro.CALL_FLOW_MESSAGES]
OUTLIER_METRICS = ("cfg_recovery_ms", "drb_recovery_ms")


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def metadata(d, p):
    label = re.sub(r'^\d{8}T\d{6}Z-', '', d.name)
    scenario = "rlf" if label in ("rlf", "rlf-split") else p.get("name") or p.get("fault") or p.get("scenario", label)
    version = parse_params(read(d / "versions.txt"))
    cpu, source = cpu_set(version)
    fade = read(d / "fade.txt")
    direction = fade_dir(label, p, fade + read(d / "fade-cause.txt") + read(d / "fade2.txt"))
    custom = any(k in p for k in ("timers_overlay", "du_t310_ms", "du_n310"))
    info = dict(run=d.name, scenario=scenario, stop=p.get("stop"),
                oai=version.get("oai_ref"), commit=version.get("oai_commit"), cpuset=cpu,
                cpu_source=source if cpu else None, serving_du=p.get("serving_du"), fade=direction,
                loss_db=number(p.get("loss_db")) if direction else None,
                seconds=number(p.get("seconds")), ramp_s=number(p.get("ramp_s")),
                timers="custom" if custom else "standard", overlay=p.get("timers_overlay"),
                t310_ms=p.get("du_t310_ms"), n310=p.get("du_n310"),
                dl_virtual_s=None, dl_wall_s=None, ul_virtual_s=None, ul_wall_s=None)
    for ul, virtual, wall in re.findall(r'^(UL[^\n]*?: )?fade virtual=([\d.]+)s wall=([\d.]+)s', fade, re.M):
        link = "ul" if ul or direction == "ul" else "dl"
        info[link + "_virtual_s"] = number(virtual)
        info[link + "_wall_s"] = number(wall)
    return info


def elapsed(start, end):
    return round(1000 * (end - start), 3) if start is not None and end is not None else None


def session_data(s):
    c = s.ctx
    data = dict(session=s.session_id, outcome=s.outcome.value, reason=s.outcome_reason,
                old_rnti=ro.hx(c.old_rnti), new_rnti=ro.hx(c.new_rnti),
                cell=c.cell_change.value if c.cell_change else None,
                e1_late_ms=s.r(45).details.get("late_ms"),
                pdcp_wait_ms=elapsed(c.t("t_drb_rx"), c.t("t_drb")))
    data.update(zip(METRICS, (v for _, v, _ in ro.session_metrics(s))))
    start, end = s.rt(31, "SEND"), s.rt(32, "RECV")
    data["ra_to_srb1_ms"] = elapsed(start, end)
    if start is not None and end is not None:
        # RLC không ghi RNTI ở từng phân đoạn. Chỉ thống kê cửa sổ của DU trong lab một UE.
        parts = s.find_all(s.du_new, r'RLC received PDU sn 0 so \d+ .*data_size = (\d+)', start, end)
        if parts and sum(int(h.g(1)) for h in parts) == s.r(32).details.get("sdu_size"):
            data["rlc_segments"] = "+".join(h.g(1) for h in parts)
            data["ra_to_first_part_ms"] = elapsed(start, parts[0].t)
        data["harq_warnings"] = len(s.find_all(s.du_new, rf'Unexpected ULSCH HARQ .*RNTI 0x{ro.rx_hex(c.new_rnti)}\b',
                                              start, end))
        msg4 = s.rt(30, "SEND")
        if msg4 is not None:
            data["rlc_retx"] = len(s.find_all(s.du_new, r'RLC retransmit PDU', msg4, end))
    for step in s.business_steps:
        times = [e.rec.mono for i in step.msg_ids for e in s.r(i).evidence if e.rec.mono is not None]
        data[f"step_{step.step_id:02d}_span_ms"] = elapsed(min(times), max(times)) if len(times) >= 2 else None
    for r in s.results:
        data[f"msg_{r.msg_def.msg_id:02d}_from_req_ms"] = elapsed(c.t("t_req"), r.t)
    return data


def analyze(d, p, info):
    """Một dòng cho mỗi phiên, hoặc một dòng trống phần phiên khi chưa có Request/UL failure."""
    info.update(ping_stats(read(d / "ping.txt"), p))
    status = run_status(p)
    sessions = []
    if d.name.endswith("-baseline"):
        status = "BASELINE"
    elif not status or status in ("TRIGGER_ERROR", "ANALYSIS_ERROR") or (status == "ABORTED" and "trigger" in p):
        try:
            paths = ro.resolve_paths(SimpleNamespace(run_dir=str(d), du=None, du2=None, cucp=None, cuup=None))
            az = ro.ReestablishmentFlowAnalyzer(paths)
            az.run_analysis()
            sessions = [session_data(s) for s in az.sessions]
            status = run_status(p, az)
            info.update(self_recoveries=az.self_recoveries,
                        request_seen=any(s.anchor is not None for s in az.sessions))
        except SystemExit as exc:
            status = status or ("UNSUPPORTED" if (d / "gnb.log").exists() else "MISSING_LOG")
            info["error"] = str(exc)
        except Exception as exc:
            status = status or "ANALYSIS_ERROR"
            info["error"] = f"{type(exc).__name__}: {exc}"
    info.update(run_status=status, included=status not in EXCLUDED)
    return [info | data for data in (sessions or [{}])]


def percentile(values, q):
    """Phân vị nội suy tuyến tính giữa hai quan sát lân cận."""
    xs = sorted(values)
    k = (len(xs) - 1) * q
    return xs[int(k)] + (k - int(k)) * (xs[math.ceil(k)] - xs[int(k)])


def mark_outliers(successes):
    # Chỉ so với cùng cấu hình đo. Giữ các điểm ngoại lệ trong mẫu.
    groups = defaultdict(list)
    for row in successes:
        groups[tuple(row.get(k) for k in ("scenario", "commit", "cpuset", "cpu_source", "serving_du", "fade", "loss_db",
                                          "seconds", "ramp_s", "overlay", "t310_ms", "n310", "cell"))].append(row)
    for group in groups.values():
        for key in OUTLIER_METRICS:
            values = [r[key] for r in group if r.get(key) is not None]
            if len(values) < 4:
                continue
            q1, q3 = percentile(values, .25), percentile(values, .75)
            margin = 1.5 * (q3 - q1)
            for r in group:
                if r.get(key) is not None:
                    r[key + "_outlier"] = not (q1 - margin <= r[key] <= q3 + margin)


def describe(name, group, fields):
    print(f"\n{name} (ms)")
    print(f"{'Chỉ số':25} {'n':>4} {'Min':>10} {'Median':>10} {'P95':>10} {'Max':>10} {'SD mẫu':>10}")
    for k in fields:
        vals = [r[k] for r in group if r.get(k) is not None]
        if not vals:
            continue
        sd = f"{statistics.stdev(vals):.3f}" if len(vals) > 1 else "–"
        print(f"{k:25} {len(vals):4} {min(vals):10.3f} {statistics.median(vals):10.3f} "
              f"{percentile(vals, .95):10.3f} {max(vals):10.3f} {sd:>10}")


def counts(items):
    return ", ".join(f"{k}={v}" for k, v in sorted(Counter(items).items())) or "–"


def report(rows, successes, steps):
    runs = list({r["run"]: r for r in rows}.values())
    valid = [r for r in runs if r["included"]]
    sessions = [r for r in rows if r["included"] and r.get("session")]
    print(f"Lượt hợp lệ {len(valid)}/{len(runs)}. Loại khỏi mẫu  " +
          counts(r["run_status"] for r in runs if not r["included"]))
    print("Theo lượt  " + counts(r["run_status"] for r in valid))
    print(f"Theo phiên hợp lệ ({len(sessions)})  " + counts(r["outcome"] for r in sessions))
    for key in ("oai", "cpuset", "cpu_source", "fade", "seconds", "ramp_s", "timers"):
        print(f"{key:12} " + counts(str(r.get(key) if r.get(key) is not None else "–") for r in valid))
    print("\nKịch bản        Lượt    Có Request    SUCCESS / phiên")
    for name in sorted({r["scenario"] for r in valid}):
        group = [r for r in valid if r["scenario"] == name]
        ss = [r for r in sessions if r["scenario"] == name]
        ok = sum(r["outcome"] == "SUCCESS" for r in ss)
        rate = f"{ok / len(ss):.1%}" if ss else "–"
        print(f"{name:16} {len(group):4} {sum(r['request_seen'] for r in group):13}    {ok}/{len(ss)}  {rate}")
    fade = [r for r in valid if r["scenario"] == "rlf" and r["loss_db"] is not None]
    if fade:
        print("\nFade theo dB và cấu hình     Có Request / lượt    UL tự hồi (lượt không Request)")
        groups = defaultdict(list)
        for r in fade:
            groups[(r["loss_db"], r["fade"], r["seconds"], r["ramp_s"], r["timers"], r["overlay"])].append(r)
        for key, group in sorted(groups.items(), key=lambda kv: (kv[0][0], str(kv[0]))):
            n = sum(r["request_seen"] for r in group)
            print(f"{key[0]:5g} {key[1]} {key[2]}s ramp={key[3]} {key[5] or key[4]}  "
                  f"{n}/{len(group)} ({n/len(group):.1%})    {sum(r['run_status']=='UL_SELF_RECOVERY' for r in group)}")
    by_timer = defaultdict(list)
    for row in successes:
        key = (row["overlay"] or row["timers"], row["t310_ms"], row["n310"])
        by_timer[key].append(row)
    for (timer, t310, n310), selected in by_timer.items():
        label = timer + (f" T310={t310} ms" if t310 else "") + (f" N310={n310}" if n310 else "")
        describe(f"Phiên SUCCESS trong phạm vi lọc, timer {label}", selected,
                 METRICS + ("pdcp_wait_ms", "ra_to_srb1_ms", "ra_to_first_part_ms"))
        print("\nRLC #31–32     n     Median RA→SRB1 / CFG / DRB (ms)     HARQ cảnh báo   RLC phát lại #30–32")
        for name in sorted({r["rlc_segments"] for r in selected if r.get("rlc_segments")}):
            group = [r for r in selected if r.get("rlc_segments") == name]
            med = [statistics.median(r[k] for r in group) for k in ("ra_to_srb1_ms", "cfg_recovery_ms", "drb_recovery_ms")]
            print(f"{name:12} {len(group):3}   " + " / ".join(f"{x:9.3f}" for x in med)
                  + f"       {sum(r['harq_warnings'] for r in group):5}                {sum(r.get('rlc_retx', 0) for r in group):5}")
        for r in selected:
            flags = [k for k in OUTLIER_METRICS if r.get(k + "_outlier")]
            if flags:
                print(f"Ngoại lệ IQR  {r['run']} phiên {r['session']}  " + ", ".join(flags))
        if steps:
            describe("Khoảng từ bằng chứng đầu đến cuối mỗi bước", selected, STEP_FIELDS)
    for row in rows:
        if row.get("error") or row.get("outcome") == "ANALYSIS_ERROR":
            print(row["run"], row.get("error") or row["reason"], file=sys.stderr)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", type=Path, default=RUNS, help="thư mục chứa các lượt (mặc định lab/runs)")
    ap.add_argument("--scenario", help="rlf, fallback, e1-pause, ...")
    ap.add_argument("--loss", dest="loss_db", type=float, help="mức suy hao khai báo (dB)")
    ap.add_argument("--seconds", type=float, help="thời gian giữ fade khai báo (s)")
    ap.add_argument("--ramp", dest="ramp_s", type=float, help="thời gian mỗi sườn (s)")
    ap.add_argument("--du", dest="serving_du", choices=["oai-du", "oai-du2"])
    ap.add_argument("--cpuset", help="tập CPU ghi nhận, ví dụ 1-3")
    ap.add_argument("--fade", choices=["dl", "ul", "both"])
    ap.add_argument("--timers", choices=["standard", "custom"], help="standard = không ghi nhận override")
    ap.add_argument("--steps", action="store_true", help="in thêm thời gian từng bước")
    ap.add_argument("--export", choices=["csv"], help="CSV chi tiết ra stdout, có cột included đánh dấu mẫu hợp lệ")
    ap.add_argument("--out", type=Path, help="ghi CSV ra file mới thay vì stdout")
    args = ap.parse_args(argv)
    if not args.runs.is_dir():
        ap.error(f"không thấy {args.runs}")
    rows = []
    columns = []
    for d in sorted(args.runs.iterdir()):
        if not d.is_dir() or d.is_symlink() or d.name.startswith("."):
            continue
        p = parse_params(read(d / "params.txt"))
        info = metadata(d, p)
        if all(getattr(args, k) in (None, info[k]) for k in ("scenario", "loss_db", "seconds", "ramp_s",
                                                              "serving_du", "fade", "timers", "cpuset")):
            if not columns:
                columns = list(info)
            rows.extend(analyze(d, p, info))
    if not rows:
        ap.error("không có lượt phù hợp")
    successes = [r for r in rows if r["included"] and r.get("outcome") == "SUCCESS"]
    mark_outliers(successes)
    if args.export or args.out:
        # Giữ cùng tiêu đề kể cả khi lọc ra toàn lượt không có phiên.
        columns += ["run_status", "included", "error", "self_recoveries", "request_seen",
                    *ping_stats("", {}), "session", "outcome", "reason", "old_rnti", "new_rnti", "cell",
                    "e1_late_ms", *METRICS, "pdcp_wait_ms", "ra_to_srb1_ms", "rlc_segments",
                    "ra_to_first_part_ms", "harq_warnings", "rlc_retx",
                    *(k + "_outlier" for k in OUTLIER_METRICS), *STEP_FIELDS, *MESSAGE_FIELDS]
        try:
            with (args.out.open("x", encoding="utf-8", newline="") if args.out else nullcontext(sys.stdout)) as stream:
                writer = csv.DictWriter(stream, fieldnames=columns)
                writer.writeheader()
                writer.writerows(rows)
        except OSError as exc:
            ap.error(str(exc))
    else:
        report(rows, successes, args.steps)


if __name__ == "__main__":
    main()
