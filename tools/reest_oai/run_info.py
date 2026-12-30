"""Thông tin lượt chạy dùng chung cho lab.sh, thống kê và web. Ping độc lập với RRC."""

import re
from pathlib import Path

import reest_oai as ro


EXCLUDED = {"CAPTURING", "ABORTED", "TRIGGER_ERROR", "PREFLIGHT_FAILED", "ANALYSIS_ERROR",
            "INCOMPLETE", "UNSUPPORTED", "MISSING_LOG", "BASELINE"}


def read(path):
    return path.read_text(errors="replace") if path.is_file() else ""


def capture_metadata(text):
    """Loại kết luận lưu trong params.txt đời cũ, kể cả các cặp key=value lồng trong last_check."""
    return re.sub(r"(?<!\S)last_check=\S*", "", text)


def parse_params(text):
    out = {}
    for key, value in re.findall(r'(\w+)=(\S+)', capture_metadata(text)):
        out.setdefault(key, value)
    return out


def fade_dir(label, params, fade_log):
    """Trước 4/12 lab chỉ fade DL. Không ghi nhận fade nếu trigger chưa chạy."""
    if not params or "ploss=" not in fade_log:
        return None
    if label == "sc-ul-only":
        return "ul"
    return "both" if params.get("fade_ul") == "1" else "dl"


def cpu_set(versions):
    """Giữ riêng nguồn giá trị, đặc biệt khi chạy up và rlf với môi trường khác nhau."""
    sets = {v for k, v in versions.items() if k.startswith("cpuset_oai_")}
    if sets:
        return " / ".join(sorted(sets)), "docker"
    return versions.get("OAI_LAB_CPUSET"), "env"


def ping_stats(text, params):
    """Theo ping -D. Đo tới lúc dừng ping, với log cũ dùng until làm xấp xỉ.

    Một vài gói cuối có thể còn đang bay khi pkill. Chỉ kết luận mất tới
    cuối khi thiếu ít nhất 4 gói liên tiếp (ping 4 Hz) và im lặng >= 1 s.
    """
    trigger = ro.utc_epoch(params.get("trigger", ""))
    end = ro.utc_epoch(params.get("ping_end", params.get("until", "")))
    replies = [(float(t), int(n)) for t, n in re.findall(
        r'^\[(\d+\.\d+)\]\s+.*?bytes from .*?icmp_seq=(\d+)', text, re.M)]
    summary = re.search(r'(\d+) packets transmitted, (\d+) received.*?([\d.]+)% packet loss', text)
    sent = int(summary[1]) if summary else None
    last = replies[-1][0] if replies else None
    tail = max(0, sent - max((n for _, n in replies), default=0)) if sent is not None else None
    silence = round((end - last) * 1000, 3) if end and last and end >= last else None
    gaps = [b[0] - a[0] for a, b in zip(replies, replies[1:])]
    pre = sum(t < trigger for t, n in replies) if trigger else None
    post = len(replies) - pre if pre is not None else None
    recovered = None
    if trigger and pre:
        if tail is not None and tail >= 4 and silence is not None and silence >= 1000:
            recovered = False
        elif summary and any(b[0] >= trigger and b[1] > a[1] + 1 for a, b in zip(replies, replies[1:])):
            recovered = True
    return dict(replies=len(replies), transmitted=sent, replies_before=pre, replies_after=post,
                packet_loss_percent=float(summary[3]) if summary else None,
                max_gap_ms=round(max(gaps) * 1000, 3) if gaps else None, last_reply_time=last,
                trailing_unanswered=tail, trailing_outage_ms=silence if tail else (0 if tail == 0 else None),
                ping_recovered=recovered)


def run_status(params, az=None):
    """Chất lượng lượt thu ưu tiên hơn kết luận của một phiên riêng lẻ."""
    stop = params.get("stop")
    if stop in ("aborted", "trigger_error", "analysis_error", "preflight_failed"):
        return stop.upper()
    if "until" not in params and not stop and ("trigger" in params or "kind" in params):
        return "CAPTURING"
    if az is None:
        return None
    outcomes = {s.outcome.value for s in az.sessions}
    if "ANALYSIS_ERROR" in outcomes:
        return "ANALYSIS_ERROR"
    if stop == "max" or "INCOMPLETE" in outcomes:
        return "INCOMPLETE"
    if not outcomes:
        if not any(az.last_mono.get(src) is not None for src in ro.DU_SOURCES):
            return "INCOMPLETE"
        return "UL_SELF_RECOVERY" if az.self_recoveries else "NO_UL_FAILURE"
    return next(k for k in ("FAILED", "DROPPED", "NO_REESTABLISHMENT", "E1_LATE", "RRC_CONFIRMED",
                             "FALLBACK_RRCSETUP", "SUCCESS") if k in outcomes)


if __name__ == "__main__":
    import sys

    directory = Path(sys.argv[1])
    p = parse_params(read(directory / "params.txt"))
    stats = ping_stats(read(directory / "ping.txt"), p)
    if stats["max_gap_ms"] is not None:
        print(f"max_gap={stats['max_gap_ms'] / 1000:.3f}s (giữa hai phản hồi)")
    print(" ".join(f"{k}={v if v is not None else 'NA'}" for k, v in stats.items()))
