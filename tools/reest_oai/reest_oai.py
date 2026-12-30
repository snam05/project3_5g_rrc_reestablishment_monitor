#!/usr/bin/env python3
"""
====================================================================================================
     OAI 5G RRC RE-ESTABLISHMENT SIGNALING FLOW ANALYZER  (split CU-CP / CU-UP / DU, RFsimulator)
====================================================================================================
Nguồn sự thật: OAI tag 2026.w47 (commit 75d439de6f4f), lab `lab/compose.split.yaml`.

 10 lifeline (UE chỉ là lifeline vẽ, không có log):
  UE    : không có log; bản tin Uu chỉ thấy ở phía DU
  DU    : MAC, RLC, F1AP/GTP (F1-C + F1-U)
  CU-CP : F1AP, RRC, PDCP-C, NGAP
  CU-UP : E1AP, PDCP-U (+ GTP-U)

Quy tắc:
  - Mỗi bản tin nghiệp vụ trong thiết kế OAI phải có bằng chứng log trực tiếp. Không có trạng thái
    "inferred": không suy một bản tin từ bước sau.
  - Chỉ dùng log gNB (du.log, du2.log, cucp.log, cuup.log): ngoài thực tế không lấy được log UE, log AMF.
  - Bản tin giữa hai node gNB (F1AP, F1-U, E1AP) cần bằng chứng ở CẢ phía gửi và phía nhận.
    Ghi rõ phía thiếu và chuỗi log mong đợi. Thiếu debug ở #25 hoặc #57 nhưng CU-CP nhận đủ
    hai Complete thì ghi RRC_CONFIRMED, giữ bản tin thiếu bằng chứng ở INCOMPLETE.
  - Bản tin Uu chỉ có phía DU: UE -> DU cần DU nhận; DU -> UE cần DU gửi, và được xác nhận bằng bản tin UE gửi lên
    sau đó (REPLIES). NGAP chỉ có phía CU-CP.
  - Mỗi thủ tục class 1 (có Response/Complete theo ASN.1) có Response trong cùng bước nghiệp vụ.
  - Dừng nhánh bị chặn. Nhánh RRC #48–55 chạy song song với E1 #45–47.
  - Thứ tự và tên bản tin theo mã OAI (không theo doc/RRC/rrc-dev.md, xem ghi chú DOC_DEVIATIONS).

Đầu vào: thư mục run của `lab.sh rlf|scenario|fault` (du.log, [du2.log], cucp.log, cuup.log). ue.log và core.log
nếu có trong thư mục đều bị bỏ qua.
Log CU-CP/DU cần `--log_config.ASN1_debug 1` để có XER của PDU F1AP nhận được. Thiếu XER thì
không thể kiểm đủ các bản tin F1AP mà phía nhận không có log riêng.
====================================================================================================
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

OAI_TAG = "2026.w47"
OAI_COMMIT = "75d439de6f4fb37c7e53b21774273f172f18cecb"

# Dung sai thứ tự in giữa các thread/container dùng chung CLOCK_MONOTONIC (giây).
TOL = 0.003
# Thời gian chờ mặc định cho một bằng chứng sau bằng chứng trước (giây).
WAIT = 5.0
# Cửa sổ ghép thông thường của parser, không phải timer của OAI.
E1_WINDOW = 1.0
# NR SRB1 dùng SN 12 bit và luôn có MAC-I (nr_pdcp_entity.c:68–86).
SRB_OVERHEAD = 2 + 4
# Log của nguồn thiếu bằng chứng kết thúc trong khoảng này sau bằng chứng cuối -> INCOMPLETE thay vì BLOCKED.
# Khi đang thu (lab.sh, --check) dùng --gap = CAPTURE_WAIT để không chốt "chặn" lúc log còn chạy.
INCOMPLETE_GAP = 1.0
# Bản tin kết thúc theo timer của UE chứ không theo bản tin trước: chờ ít nhất chừng này giây (sau bằng chứng
# trước) mới coi là chặn. #2 của phiên chỉ có UL failure: UE dò cell tới khi đồng bộ hoặc T311 hết.
SETTLE_MIN = {2: 15.0}
# Phiên chỉ có UL failure: chờ chừng này giây (log DU) mà CU-CP không nhận request với C-RNTI đó -> UE không
# re-establish. Đây là cửa sổ quan sát theo đồng hồ máy, độc lập với T311/T301 của UE.
NO_REEST_WAIT = 15.0
# Request có C-RNTI R: tìm UL failure của R trong chừng này giây trước t_req.
UL_FAIL_LOOKBACK = 60.0

DOC_DEVIATIONS = (
    "doc/RRC/rrc-dev.md vẽ E1 Bearer Context Modification trước F1 UE Context Modification và không vẽ "
    "F1 UE Context Modification thứ hai (RRCReconfigurationCompleteIndicator). Mã 2026.w47 gửi F1 Mod "
    "(query) -> Response -> E1 Mod song song RRCReconfiguration -> F1 Mod (complete indicator); tool theo mã."
)


# ==================================================================================================
# 1. ENTITY & STATUS DEFINITIONS
# ==================================================================================================

class Entity(Enum):
    UE = "UE"
    MAC = "MAC"          # DU MAC (gNB_scheduler_*)
    RLC = "RLC"          # DU RLC (nr_rlc)
    F1_DU = "F1_DU"      # DU F1AP + F1-U GTP-U
    F1_CU = "F1_CU"      # CU-CP F1AP
    RRC = "RRC"          # CU-CP RRC (rrc_gNB.c)
    PDCP_C = "PDCP_C"    # CU-CP PDCP (SRB)
    NGAP = "NGAP"        # CU-CP NGAP (-> AMF)
    E1_UP = "E1_UP"      # CU-UP E1AP
    PDCP_U = "PDCP_U"    # CU-UP PDCP (DRB) + SDAP + GTP-U


class Source(Enum):
    DU = "DU"
    DU2 = "DU2"      # DU thứ hai của cùng gNB (lab 2 DU: oai-du2, PCI 1); không bắt buộc
    CUCP = "CUCP"
    CUUP = "CUUP"


LOG_FILES = {Source.DU: "du.log", Source.DU2: "du2.log", Source.CUCP: "cucp.log", Source.CUUP: "cuup.log"}
DU_SOURCES = (Source.DU, Source.DU2)


class DuRole(Enum):
    """Vai của DU trong một phiên; ProcedureSession.real() đổi sang log thật (du.log hoặc du2.log).

    NEW: DU nơi UE gửi RRCReestablishmentRequest (RA, Msg3, F1 Initial UL, ...).
    OLD: DU đang giữ UE cũ lúc RLF (UL failure, F1 UEContextReleaseCommand ở nhánh khác DU).
    Cùng cell thì hai vai là một DU."""
    NEW = "DU"
    OLD = "DU_OLD"


class CellChange(Enum):
    SAME_CELL = "same_cell"              # cùng PCI, cùng DU: nhánh A
    OTHER_DU = "other_du"                # khác PCI, khác DU của cùng gNB: nhánh B (rrc_gNB.c:1679)
    OTHER_CELL_SAME_DU = "other_cell_same_du"   # khác PCI, cùng DU: OAI fallback RRCSetup (rrc_gNB.c:1719)
    ROLLBACK = "rollback"                # nhánh C: quay về cell nguồn sau handover hỏng


CELL_CHANGE_TEXT = {
    CellChange.SAME_CELL: "cùng cell",
    CellChange.OTHER_DU: "khác cell, khác DU",
    CellChange.OTHER_CELL_SAME_DU: "khác cell, cùng DU",
    CellChange.ROLLBACK: "quay về cell nguồn sau HO hỏng",
}


class StepStatus(Enum):
    PASS = "PASS"
    WARN = "WARN"              # qua được nhưng OAI có cảnh báo
    FALLBACK = "FALLBACK"      # nhánh fallback RRCSetup
    FAIL = "FAIL"
    SKIPPED = "SKIPPED"        # nhánh không áp dụng (có lý do)
    INCOMPLETE = "INCOMPLETE"  # chưa tới (fail-fast) hoặc log kết thúc


class FlowStatus(Enum):
    SUCCESS = "SUCCESS"            # đủ bằng chứng (gửi + nhận) -> xanh, nét liền
    WARN = "WARN"                  # đủ bằng chứng nhưng có cảnh báo -> vàng
    BLOCKED = "BLOCKED"            # thiếu bằng chứng hoặc nhánh lỗi -> đỏ
    FALLBACK = "FALLBACK"          # nhánh fallback -> vàng
    SKIPPED = "SKIPPED"            # nhánh không áp dụng -> xám, chấm
    NOT_ANALYZED = "NOT_ANALYZED"  # sau BLOCKED -> xám
    INCOMPLETE = "INCOMPLETE"      # log kết thúc trước khi thấy bằng chứng -> mờ


class Outcome(Enum):
    SUCCESS = "SUCCESS"
    FALLBACK_RRCSETUP = "FALLBACK_RRCSETUP"
    NO_REEST = "NO_REESTABLISHMENT"   # DU mất UE (UL failure) nhưng CU-CP không nhận request nào với C-RNTI đó
    DROPPED = "DROPPED"
    FAILED = "FAILED"
    INCOMPLETE = "INCOMPLETE"
    ANALYSIS_ERROR = "ANALYSIS_ERROR"
    E1_LATE = "E1_LATE"
    RRC_CONFIRMED = "RRC_CONFIRMED"  # đủ hai Complete ở CU-CP, thiếu log debug để kiểm toàn tuyến


class BusinessStep:
    """Một bước nghiệp vụ của thủ tục re-establishment theo OAI."""

    def __init__(self, step_id: int, name: str, desc: str, msg_ids: List[int], anchor: str, case: str = ""):
        self.step_id = step_id
        self.case = case
        self.name = name
        self.desc = desc
        self.msg_ids = msg_ids
        self.anchor = anchor
        self.status = StepStatus.INCOMPLETE
        self.failure_reason: Optional[str] = None


# ==================================================================================================
# 2. LOG RECORDS & XER
# ==================================================================================================

RE_DOCKER = re.compile(r'^(?P<container>[\w.-]+)\s+\|\s(?P<rest>.*)$')
RE_UTC = re.compile(r'^(?P<utc>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+Z)\s?(?P<rest>.*)$')
# \s* đầu dòng: khi luồng khác đang in khối XER, phần thụt lề của nó có thể dính vào trước dòng log OAI
# (đã gặp ở CU-CP: "<spaces>10386.179217 [F1AP] D (CU_send_DL_RRC_MESSAGE_:62) CU send DL_RRC_MESSAGE_TRANSFER").
RE_OAI = re.compile(
    r'^\s*(?P<mono>\d+\.\d{6}) \[(?P<mod>[A-Z0-9_]+)\]\s+(?P<lvl>[A-Z])\s+'
    r'(?:\((?P<func>[^():\s]+):(?P<cl>\d+)\)\s+)?(?P<msg>.*)$')
# Dòng log OAI dính sau một mảnh XER do thread khác in dở (xer_fprint không in nguyên dòng), ví dụ ở CU-CP lab
# 20261203T171911Z: "</ab100411.016827 [E1AP]   D (E1AP_CUCP_task:676)  CUCP received ...". Chỉ nhận khi có đủ
# "(hàm:dòng)" để không nhầm với số trong nội dung XER.
RE_OAI_EMBED = re.compile(r'\d+\.\d{6} \[[A-Z0-9_]+\]\s+[A-Z]\s+\([^():\s]+:\d+\)\s')
RE_XER_ROOT = re.compile(r'^<([A-Za-z0-9-]+)>$')


# ---- Múi giờ hiển thị ---------------------------------------------------------------------------
# Log Docker và tên thư mục run luôn là UTC; chỉ phần hiển thị đổi sang múi giờ này.
# Chọn bằng --tz hoặc biến môi trường REEST_TZ (tên IANA, ví dụ Asia/Ho_Chi_Minh, UTC);
# không đặt thì theo múi giờ của máy (/etc/localtime).

def system_tz_name() -> str:
    target = os.path.realpath("/etc/localtime")
    return target.split("/zoneinfo/", 1)[1] if "/zoneinfo/" in target else "UTC"


DISPLAY_TZ_NAME = "UTC"
DISPLAY_TZ: Any = timezone.utc


def set_display_tz(name: Optional[str] = None) -> str:
    """Đặt múi giờ hiển thị; tên sai -> ValueError."""
    global DISPLAY_TZ, DISPLAY_TZ_NAME
    name = name or os.environ.get("REEST_TZ") or system_tz_name()
    try:
        DISPLAY_TZ = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"múi giờ không hợp lệ: {name!r} (ví dụ Asia/Ho_Chi_Minh, UTC)") from None
    DISPLAY_TZ_NAME = name
    return name


def tz_abbr() -> str:
    """Viết tắt hiện tại của múi giờ hiển thị, ví dụ '+07' hoặc 'UTC'."""
    return datetime.now(DISPLAY_TZ).strftime("%Z")


def local_dt(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, DISPLAY_TZ)


def utc_to_local(utc: str, fmt: str = "%H:%M:%S.%f") -> Optional[str]:
    """Timestamp Docker (UTC, tới nano giây) -> chuỗi theo múi giờ hiển thị (giữ đúng micro giây)."""
    try:
        head, _, frac = utc.rstrip('Z').partition('.')
        dt = datetime.strptime(head, "%Y-%m-%dT%H:%M:%S").replace(
            microsecond=int((frac + "000000")[:6]), tzinfo=timezone.utc)
    except (ValueError, AttributeError):
        return None
    return dt.astimezone(DISPLAY_TZ).strftime(fmt)


try:
    set_display_tz()
except ValueError as _exc:  # REEST_TZ sai: báo rồi dùng UTC; main() sẽ dừng hẳn nếu chạy CLI
    sys.stderr.write(f"[WARN] {_exc}, dùng UTC\n")


def utc_epoch(utc: str) -> Optional[float]:
    """'2026-12-02T13:41:44.001945453Z' -> giây epoch (giữ phần lẻ tới micro giây)."""
    try:
        head, frac = utc.rstrip('Z').split('.')
        base = datetime.strptime(head, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=None)
        epoch = (base - datetime(1970, 1, 1)).total_seconds()
        return epoch + float("0." + frac)
    except ValueError:
        return None


class Xer:
    """XER (ASN.1 XML) của một PDU F1AP/E1AP/NGAP hoặc một bản tin RRC."""

    RE_HEAD = re.compile(r'<(initiatingMessage|successfulOutcome|unsuccessfulOutcome)>\s*'
                         r'<procedureCode>(\d+)</procedureCode>.*?<value>\s*<([A-Za-z0-9-]+)>', re.S)
    RE_IE = re.compile(r'<id>(\d+)</id>\s*<criticality>.*?</criticality>\s*<value>\s*(.*?)\s*</value>', re.S)
    RE_RRC = re.compile(r'<c1>\s*<([A-Za-z0-9-]+)>', re.S)
    RE_XID = re.compile(r'<rrc-TransactionIdentifier>(\d+)</rrc-TransactionIdentifier>')

    def __init__(self, lines: List[str]):
        self.text = "\n".join(lines)
        m = RE_XER_ROOT.match(lines[0]) if lines else None
        self.root = m.group(1) if m else None
        h = self.RE_HEAD.search(self.text)
        self.kind = h.group(1) if h else None
        self.proc = int(h.group(2)) if h else None
        self.name = h.group(3) if h else None
        self.ies: Dict[int, List[str]] = {}
        for ie_id, val in self.RE_IE.findall(self.text):
            self.ies.setdefault(int(ie_id), []).append(val)
        r = self.RE_RRC.search(self.text)
        self.rrc_msg = r.group(1) if r else None
        x = self.RE_XID.search(self.text)
        self.xid = int(x.group(1)) if x else None

    def ie_int(self, ie_id: int) -> Optional[int]:
        for val in self.ies.get(ie_id, []):
            m = re.search(r'>\s*(\d+)\s*<', val)
            if m:
                return int(m.group(1))
        return None

    def ie_tag_int(self, tag: str) -> Optional[int]:
        m = re.search(rf'<\s*{re.escape(tag)}\s*>\s*(\d+)\s*<', self.text)
        return int(m.group(1)) if m else None

    # Khoảng trắng trong thẻ: khi hai luồng in cùng lúc, stdout của luồng kia chen vào giữa khối XER
    # (đã gặp ở CU-CP: "<pDCP-Reestablishment    >    <true/>    </    pDCP-Reestablishment>").
    def has(self, tag: str) -> bool:
        return re.search(rf'<\s*{re.escape(tag)}\s*/?\s*>', self.text) is not None

    def flag_true(self, tag: str) -> bool:
        t = re.escape(tag)
        return re.search(rf'<\s*{t}\s*>\s*<\s*true\s*/\s*>\s*<\s*/\s*{t}\s*>', self.text) is not None

    def label(self) -> str:
        if self.proc is not None:
            return f"{self.root} {self.kind} proc {self.proc} {self.name}"
        return f"{self.root} {self.rrc_msg or ''} xid={self.xid}"


class LogRecord:
    """Một dòng log OAI (cộng khối XER đi kèm nếu có).

      source     : DU / DU2 / CUCP / CUUP
      line       : số dòng trong file (bắt đầu từ 1); line_end: dòng cuối của khối XER
      mono       : cột thời gian monotonic của OAI (giây), chung cho các container trên cùng máy
      utc        : timestamp Docker (--timestamps)
      func, code_line : "(hàm:dòng)" khi bật global_log_options line_num,function
    """
    __slots__ = ('source', 'path', 'line', 'line_end', 'utc', 'mono', 'mod', 'lvl', 'func', 'code_line',
                 'msg', 'raw', 'xer_lines', 'xer_kind', '_xer')

    def __init__(self, source: Source, path: str, line: int, utc: str, mono: Optional[float], mod: str,
                 lvl: str, func: Optional[str], code_line: Optional[int], msg: str, raw: str):
        self.source = source
        self.path = path
        self.line = line
        self.line_end = line
        self.utc = utc
        self.mono = mono
        self.mod = mod
        self.lvl = lvl
        self.func = func
        self.code_line = code_line
        self.msg = msg
        self.raw = raw
        self.xer_lines: List[str] = []
        self.xer_kind: Optional[str] = None  # DEC / ENC / BARE
        self._xer: Optional[List[Xer]] = None

    @property
    def xers(self) -> List[Xer]:
        """Các tài liệu XER gắn với record (thường 1; nhiều hơn nếu thread khác in chen vào)."""
        if self._xer is None:
            docs, cur, root = [], [], None
            for ln in self.xer_lines:
                if root is None:
                    m = RE_XER_ROOT.match(ln)
                    if not m:
                        continue
                    root, cur = m.group(1), [ln]
                    continue
                cur.append(ln)
                if ln == f"</{root}>":
                    docs.append(Xer(cur))
                    root, cur = None, []
            if cur:
                docs.append(Xer(cur))
            self._xer = docs
        return self._xer

    @property
    def where(self) -> str:
        return f"{os.path.basename(self.path)}:{self.line}"

    @property
    def code_ref(self) -> str:
        return f"({self.func}:{self.code_line})" if self.func else ""

    def short(self, width: int = 110) -> str:
        text = self.msg.strip()
        return text if len(text) <= width else text[:width - 1] + "…"


def parse_log_file(path: str, source: Source) -> Tuple[List[LogRecord], List[str]]:
    """Đọc log OAI (docker compose logs --timestamps) thành LogRecord, gom XER vào record sở hữu.

    - Khối "ASN1 DECODER/ENCODER PRINT START ... END" (f1ap_decode_pdu, e1ap_decode_pdu, e1ap_encode_send):
      mọi dòng không có tiền tố OAI ở giữa thuộc record START, kể cả khi thread khác in chen dòng OAI.
    - XER RRC/NGAP in thẳng bằng xer_fprint (không có START/END): gắn vào record OAI ngay trước đó,
      tới khi đóng thẻ gốc.
    """
    with open(path, errors="replace") as fh:
        raw_lines = fh.read().splitlines()
    records: List[LogRecord] = []
    open_blk: Optional[LogRecord] = None
    bare_owner: Optional[LogRecord] = None
    bare_root: Optional[str] = None
    last: Optional[LogRecord] = None

    def add_text(text: str, idx: int):
        """Dòng không có tiền tố OAI: thuộc khối XER đang mở, hoặc mở/tiếp khối XER in thẳng."""
        nonlocal bare_owner, bare_root
        # Một luồng E1AP có thể in START ... END bao quanh thẻ đóng RRC của
        # luồng khác. Phải đóng đúng chủ, tránh nuốt mọi UL-DCCH về sau.
        if bare_root and text == f"</{bare_root}>":
            bare_owner.xer_lines.append(text)
            bare_owner.line_end = idx
            bare_owner = bare_root = None
            return
        if text in ("<UL-DCCH-Message>", "<DL-DCCH-Message>", "<UL-CCCH-Message>", "<DL-CCCH-Message>"):
            bare_owner = bare_root = None
            if last is not None and last is not open_blk:
                bare_owner, bare_root = last, text[1:-1]
                last.xer_kind = last.xer_kind or "BARE"
                last.xer_lines.append(text)
                last.line_end = idx
                return
        if open_blk is not None and not (bare_owner and bare_owner.line > open_blk.line):
            open_blk.xer_lines.append(text)
            return
        if bare_root is not None and bare_owner is not None:
            bare_owner.xer_lines.append(text)
            bare_owner.line_end = idx
            return
        rm = RE_XER_ROOT.match(text)
        if rm and last is not None:
            bare_owner, bare_root = last, rm.group(1)
            last.xer_kind = last.xer_kind or "BARE"
            last.xer_lines.append(text)
            last.line_end = idx

    for idx, raw in enumerate(raw_lines, 1):
        rest = raw
        container = None
        m = RE_DOCKER.match(rest)
        if m:
            container, rest = m.group('container'), m.group('rest')
        utc = ""
        m = RE_UTC.match(rest)
        if m:
            utc, rest = m.group('utc'), m.group('rest')
        m = RE_OAI.match(rest)
        if m is None:
            e = RE_OAI_EMBED.search(rest)
            if e is not None:
                frag = rest[:e.start()].strip()
                if frag:
                    add_text(frag, idx)
                rest = rest[e.start():]
                m = RE_OAI.match(rest)
        if m:
            msg = m.group('msg')
            rec = LogRecord(source, path, idx, utc, float(m.group('mono')), m.group('mod'), m.group('lvl'),
                            m.group('func'), int(m.group('cl')) if m.group('cl') else None, msg, raw)
            if "PRINT START" in msg and "ASN1" in msg:
                rec.xer_kind = "DEC" if "DECODER" in msg else "ENC"
                open_blk = rec
            elif "PRINT END" in msg and "ASN1" in msg:
                if open_blk is not None:
                    open_blk.line_end = idx
                open_blk = None
                continue
            records.append(rec)
            last = rec
            continue
        text = rest.strip()
        if text:
            add_text(text, idx)
    return records, raw_lines


class Hit:
    """Kết quả tìm: record + match regex (hoặc XER khớp)."""
    __slots__ = ('rec', 'm', 'xer')

    def __init__(self, rec: LogRecord, m: Optional[re.Match] = None, xer: Optional[Xer] = None):
        self.rec = rec
        self.m = m
        self.xer = xer

    @property
    def t(self) -> float:
        return self.rec.mono

    def g(self, i: int = 1) -> Optional[str]:
        return self.m.group(i) if self.m else None


@lru_cache(maxsize=4096)
def R(pattern: str) -> re.Pattern:
    return re.compile(pattern)


# ==================================================================================================
# 3. MESSAGE DEFINITIONS / RESULTS / CONTEXT
# ==================================================================================================

class MessageDefinition:
    """Một bản tin (hoặc hành động nội bộ) trong luồng OAI.

    kind: 'inter' (giữa hai node gNB: cần gửi + nhận), 'uu_ul' (UE -> DU: cần DU nhận), 'uu_dl' (DU -> UE: cần DU
          gửi), 'ngap_out' / 'ngap_in' (CU-CP -> AMF / AMF -> CU-CP: chỉ phía CU-CP), 'intra' (giữa hai khối trong
          một node), 'self'.
    iface: giao diện + lớp thủ tục (Uu, F1AP-C1, F1AP-C2, E1AP-C1, NGAP-C1, NGAP-C2, F1-U, DU, "").
    path: 'common' | 'normal' (chỉ khi CU-CP tiếp tục re-establishment) | 'fallback' (chỉ khi fallback RRCSetup)
    """

    def __init__(self, msg_id: int, name: str, from_entity: Entity, to_entity: Entity, kind: str, path: str,
                 description: str, handler: Callable, src: List[str], branches: List[str] = (), iface: str = ""):
        self.msg_id = msg_id
        self.name = name
        self.from_entity = from_entity
        self.to_entity = to_entity
        self.kind = kind
        self.path = path
        self.description = description
        self.handler = handler
        self.src = list(src)
        self.branches = list(branches)
        self.iface = iface


class Evidence:
    __slots__ = ('role', 'label', 'rec', 'xer')

    def __init__(self, role: str, label: str, rec: LogRecord, xer: Optional[Xer] = None):
        self.role = role    # SEND / RECV / PROC
        self.label = label
        self.rec = rec
        self.xer = xer


class MessageResult:
    def __init__(self, msg_def: MessageDefinition):
        self.msg_def = msg_def
        self.status = FlowStatus.NOT_ANALYZED
        self.evidence: List[Evidence] = []
        self.missing: List[Tuple[str, str, Source]] = []
        self.details: Dict[str, Any] = {}
        self.warnings: List[str] = []
        self.reason: Optional[str] = None
        self.outcome: Optional[Outcome] = None
        self.branch_ref: Optional[str] = None
        self.t0: Optional[float] = None
        self.title: Optional[str] = None     # tên theo nhánh (ví dụ UEContextSetup thay UEContextModification)
        self.desc: Optional[str] = None      # mô tả theo nhánh
        self.refs: Optional[List[str]] = None   # [SRC] theo nhánh
        self.replies: List[Tuple[int, str, str]] = []   # (ID bản tin về, trạng thái, mô tả cặp) điền sau đánh giá

    @property
    def name(self) -> str:
        return self.title or self.msg_def.name

    @property
    def description(self) -> str:
        return self.desc or self.msg_def.description

    @property
    def src(self) -> List[str]:
        return self.refs if self.refs is not None else self.msg_def.src

    def branch_view(self, title: str, desc: str, refs: List[str]):
        self.title, self.desc, self.refs = title, desc, refs

    # --- thu bằng chứng -------------------------------------------------------------------------
    def need(self, role: str, label: str, src: Source, hit: Optional[Hit]) -> Optional[Hit]:
        if hit is not None:
            self.evidence.append(Evidence(role, label, hit.rec, hit.xer))
        else:
            self.missing.append((role, label, src))
        return hit

    def opt(self, role: str, label: str, hit: Optional[Hit]) -> Optional[Hit]:
        if hit is not None:
            self.evidence.append(Evidence(role, label, hit.rec, hit.xer))
        return hit

    # --- kết luận -------------------------------------------------------------------------------
    def block(self, reason: str, hit: Optional[Hit] = None, outcome: Optional[Outcome] = None,
              ref: Optional[str] = None):
        if hit is not None:
            self.evidence.append(Evidence("PROC", "nhánh lỗi", hit.rec, hit.xer))
        self.status = FlowStatus.BLOCKED
        self.reason = reason
        self.outcome = outcome
        self.branch_ref = ref
        return self

    def skip(self, reason: str):
        self.status = FlowStatus.SKIPPED
        self.reason = reason
        return self

    def fallback(self, reason: str, ref: Optional[str] = None):
        self.status = FlowStatus.FALLBACK
        self.reason = reason
        self.branch_ref = ref
        return self

    def warn(self, text: str, hit: Optional[Hit] = None, ref: Optional[str] = None):
        self.warnings.append(text + (f" [SRC: {ref}]" if ref else ""))
        if hit is not None:
            self.evidence.append(Evidence("PROC", "cảnh báo", hit.rec, hit.xer))

    @property
    def first(self) -> Optional[Evidence]:
        timed = [e for e in self.evidence if e.rec.mono is not None]
        return min(timed, key=lambda e: e.rec.mono) if timed else (self.evidence[0] if self.evidence else None)

    @property
    def t(self) -> Optional[float]:
        f = self.first
        return f.rec.mono if f else None

    def ev(self, role: str) -> List[Evidence]:
        return [e for e in self.evidence if e.role == role]


class FlowContext:
    """Định danh và mốc thời gian của một phiên, điền dần khi phân tích."""

    def __init__(self):
        self.old_rnti: Optional[int] = None
        self.new_rnti: Optional[int] = None
        self.pci: Optional[int] = None
        self.cause: Optional[str] = None
        self.cu_ue_id: Optional[int] = None
        self.du_ue_id: Optional[int] = None
        self.old_du_ue_id: Optional[int] = None
        self.cuup_ue_id: Optional[int] = None
        self.branch: Optional[str] = None
        self.pci_new: Optional[int] = None          # PCI của cell nhận RRCReestablishmentRequest
        self.cell_change: Optional[CellChange] = None
        self.fallback_reason: Optional[str] = None
        self.old_gone = False
        self.rapid: Optional[int] = None
        self.xid_reest: Optional[int] = None
        self.xid_reconf: Optional[int] = None
        self.f1u_teid_in: Optional[int] = None
        self.drbs_reest: List[int] = []
        self.lcid_reest: List[int] = []
        self.e1x: List[Dict[str, Optional[float]]] = []   # mốc từng lần trao đổi E1 BearerContextModification
        self.marks: Dict[str, float] = {}   # tên mốc -> mono

    def mark(self, name: str, t: Optional[float]):
        if t is not None and name not in self.marks:
            self.marks[name] = t

    def t(self, name: str) -> Optional[float]:
        return self.marks.get(name)


def hx(v: Optional[int]) -> str:
    return f"{v:04x}" if v is not None else "N/A"


def rx_rnti(v: Optional[int]) -> str:
    """RNTI trong regex: OAI in lúc %04x lúc %x (f1ap_du_rrc_message_transfer.c:78 "UE RNTI %x"), nên số 0 đứng
    đầu là tùy chọn. RNTI 085a: khớp cả "085a" và "85a"."""
    return f"0*{v:x}" if v is not None else "N/A"


def rx_hex(v: int) -> str:
    """RNTI hex không có số 0 đầu (OAI in %x ở vài chỗ, %04x ở chỗ khác)."""
    return f"0*{v:x}"


# ==================================================================================================
# 4. SESSION (tìm bằng chứng trong cửa sổ thời gian của một phiên)
# ==================================================================================================

class ProcedureSession:
    """Một phiên: anchor CU-CP 'Reestablishment RNTI X req C-RNTI Y' (có thể kèm UL failure của Y ở DU trước đó),
    hoặc chỉ một đợt UL failure ở DU mà sau đó không có request nào với C-RNTI đó (anchor=None)."""

    def __init__(self, analyzer: "ReestablishmentFlowAnalyzer", session_id: int, anchor: Optional[Hit],
                 ul_fail: Optional[Hit], t_end: float):
        self.az = analyzer
        self.session_id = session_id
        self.anchor = anchor
        self.ul_fail = ul_fail
        self.t_end = t_end
        self.ctx = FlowContext()
        self.mode = "normal"          # normal | fallback
        self.results: List[MessageResult] = []
        self.by_id: Dict[int, MessageResult] = {}
        self.business_steps: List[BusinessStep] = create_business_steps()
        self.outcome: Outcome = Outcome.INCOMPLETE
        self.outcome_reason = ""
        self.blocked_at: Optional[MessageResult] = None
        self.context_notes: List[Tuple[str, Hit]] = []
        self.du_new: Source = Source.DU
        self.du_old: Source = Source.DU
        if anchor is not None:
            self.ctx.new_rnti = int(anchor.g(1), 16)
            self.ctx.old_rnti = int(anchor.g(2), 16)
            self.ctx.pci = int(anchor.g(3))
            self.ctx.cause = anchor.g(4).strip()
            self.ctx.mark("t_req", anchor.t)
        if ul_fail is not None:
            self.ctx.mark("t_ul_fail", ul_fail.t)
            if self.ctx.old_rnti is None:
                self.ctx.old_rnti = int(ul_fail.g(1), 16)

    # --- thời điểm tham chiếu ------------------------------------------------------------------
    @property
    def t_ref(self) -> float:
        return self.ctx.t("t_req") or self.ctx.t("t_ul_fail") or 0.0

    @property
    def timestamp(self) -> str:
        rec = (self.anchor or self.ul_fail).rec
        return utc_to_local(rec.utc) or f"{rec.mono:.6f}"

    @property
    def is_overall_success(self) -> bool:
        return self.outcome == Outcome.SUCCESS

    def r(self, msg_id: int) -> Optional[MessageResult]:
        return self.by_id.get(msg_id)

    def rt(self, msg_id: int, role: Optional[str] = None, src: Optional[Source] = None) -> Optional[float]:
        """Thời điểm sớm nhất của bằng chứng (lọc theo vai trò / nguồn) của một bản tin đã phân tích."""
        res = self.by_id.get(msg_id)
        if res is None:
            return None
        times = [e.rec.mono for e in res.evidence if e.rec.mono is not None
                 and (role is None or e.role == role) and (src is None or e.rec.source == self.real(src))]
        return min(times) if times else None

    def get_step_for_msg(self, msg_id: int) -> Optional[BusinessStep]:
        return next((s for s in self.business_steps if msg_id in s.msg_ids), None)

    # --- DU của phiên ---------------------------------------------------------------------------
    def real(self, src) -> Source:
        """DuRole -> log DU thật của phiên; Source giữ nguyên."""
        if src is DuRole.NEW:
            return self.du_new
        if src is DuRole.OLD:
            return self.du_old
        return src

    def pick_dus(self):
        """Chọn DU mới (có RA/Msg3 của RNTI mới ngay trước t_req) và DU cũ (log nhắc RNTI cũ gần nhất trước
        t_ref). Lab 1 DU: cả hai là du.log."""
        dus = [s for s in DU_SOURCES if self.az.records.get(s)]
        if self.ul_fail is not None and self.anchor is None:
            self.du_new = self.du_old = self.ul_fail.rec.source
            return
        if len(dus) < 2:
            self.du_new = self.du_old = dus[0] if dus else Source.DU
            return
        c, t = self.ctx, self.t_ref

        def latest(src, pattern, t0, t1):
            h = self.find(src, pattern, t0, t1, last=True)
            return h.t if h else None

        new = old = None
        if c.new_rnti is not None and self.anchor is not None:
            pat = (rf'TC-RNTI {rx_rnti(c.new_rnti)}: initiating RA|Received SDU for CCCH length \d+ for UE {rx_rnti(c.new_rnti)}\b'
                   rf'|PUSCH with TC_RNTI 0x{rx_rnti(c.new_rnti)} received correctly')
            hits = [(tt, s) for s in dus for tt in [latest(s, pat, t - 5.0, t + TOL)] if tt is not None]
            new = max(hits)[1] if hits else None
        if c.old_rnti is not None:
            pat = rf'(?<![0-9a-fA-F]){rx_rnti(c.old_rnti)}(?![0-9a-fA-F])'
            hits = [(tt, s) for s in dus for tt in [latest(s, pat, t - 60.0, t - TOL)] if tt is not None]
            old = max(hits)[1] if hits else None
        if self.ul_fail is not None:
            old = self.ul_fail.rec.source
        self.du_new = new or old or Source.DU
        self.du_old = old or self.du_new

    # --- tìm kiếm -------------------------------------------------------------------------------
    def _window(self, src, t0: float, t1: float) -> Tuple[List[LogRecord], int, int]:
        recs, monos = self.az.sorted_records(self.real(src))
        return recs, bisect_left(monos, t0), bisect_right(monos, t1)

    def find(self, src: Source, pattern: str, t0: float, t1: Optional[float] = None,
             pred: Optional[Callable[[re.Match, LogRecord], bool]] = None, last: bool = False) -> Optional[Hit]:
        if t0 is None:
            return None
        t1 = min(t0 + WAIT if t1 is None else t1, self.t_end)
        recs, i, j = self._window(src, t0, t1)
        rx = R(pattern)
        rng = range(j - 1, i - 1, -1) if last else range(i, j)
        for k in rng:
            rec = recs[k]
            m = rx.search(rec.msg)
            if m and (pred is None or pred(m, rec)):
                return Hit(rec, m)
        return None

    def find_all(self, src: Source, pattern: str, t0: float, t1: float) -> List[Hit]:
        recs, i, j = self._window(src, t0, min(t1, self.t_end))
        rx = R(pattern)
        out = []
        for k in range(i, j):
            m = rx.search(recs[k].msg)
            if m:
                out.append(Hit(recs[k], m))
        return out

    def find_xer(self, src: Source, t0: float, t1: Optional[float] = None, root: Optional[str] = None,
                 proc: Optional[int] = None, kind: Optional[str] = None, direction: Optional[str] = None,
                 rrc_msg: Optional[str] = None, pred: Optional[Callable[[Xer], bool]] = None,
                 last: bool = False) -> Optional[Hit]:
        if t0 is None:
            return None
        t1 = min(t0 + WAIT if t1 is None else t1, self.t_end)
        recs, i, j = self._window(src, t0, t1)
        for k in (range(j - 1, i - 1, -1) if last else range(i, j)):
            rec = recs[k]
            if not rec.xer_lines or (direction and rec.xer_kind != direction):
                continue
            for x in rec.xers:
                if root and x.root != root:
                    continue
                if proc is not None and x.proc != proc:
                    continue
                if kind and x.kind != kind:
                    continue
                if rrc_msg and x.rrc_msg != rrc_msg:
                    continue
                if pred and not pred(x):
                    continue
                return Hit(rec, None, x)
        return None

    def log_ended(self, src: Source, t0: Optional[float], gap: Optional[float] = None) -> bool:
        """Bản thu kết thúc ngay sau bằng chứng cuối? Dùng log DU (in liên tục) làm mốc kết thúc bản thu;
        CU-CP/CU-UP im lặng khi không có sự kiện nên không dùng log riêng của chúng."""
        src = self.real(src)
        if self.az.last_mono.get(src) is None:
            return True
        busy = [self.az.last_mono[s] for s in DU_SOURCES if s in self.az.last_mono]
        end = max(busy) if busy else self.az.last_mono[src]
        return t0 is None or end < t0 + (INCOMPLETE_GAP if gap is None else gap)

    def until_next(self, src: Source, pattern: str, after: float, default: float = 2.0) -> float:
        """Giới hạn trên cho phía nhận: lần gửi kế tiếp cùng loại (bản tin sau chưa thể tới trước khi gửi)."""
        nxt = self.find(src, pattern, after + 1e-6, after + default)
        return nxt.t if nxt else after + default

    def scan(self, branches: List[Tuple[Source, str, str, str, str]], t0: float, t1: float):
        """Tìm nhánh đầu tiên khớp. branches: (nguồn, regex, loại, mô tả, [SRC])."""
        best = None
        for src, pattern, kind, text, ref in branches:
            hit = self.find(src, pattern, t0, t1)
            if hit and (best is None or hit.t < best[0].t):
                best = (hit, kind, text, ref)
        return best


# ==================================================================================================
# 5. BRANCH TABLES (chuỗi log + vị trí trong mã OAI 2026.w47)
# ==================================================================================================

C, P = Source.CUCP, Source.CUUP
D, DO = DuRole.NEW, DuRole.OLD     # DU mới (nơi UE re-establish) và DU cũ (giữ UE lúc mất liên lạc)
RRC_C = "openair2/RRC/NR/rrc_gNB.c"
RRC_NGAP = "openair2/RRC/NR/rrc_gNB_NGAP.c"
MAC_DL = "openair2/LAYER2/NR_MAC_gNB/mac_rrc_dl_handler.c"
RA_C = "openair2/LAYER2/NR_MAC_gNB/gNB_scheduler_RA.c"
ULSCH_C = "openair2/LAYER2/NR_MAC_gNB/gNB_scheduler_ulsch.c"

BR_VALIDATE = [
    (C, r'Invalid physCellId', "DROP", "physCellId ngoài 0..1007, bỏ yêu cầu (UE chờ T301)", f"{RRC_C}:1555"),
    (C, r'C-RNTI \w+ out of range', "DROP", "C-RNTI ngoài dải, bỏ yêu cầu (UE chờ T301)", f"{RRC_C}:1561"),
    (C, r'received CCCH message, but no corresponding DU found', "DROP", "không thấy DU, bỏ yêu cầu", f"{RRC_C}:1567"),
    (C, r'no corresponding cell found for nr_cellid', "DROP", "không thấy cell trong DU, bỏ yêu cầu", f"{RRC_C}:1574"),
    (C, r'no MeasurementTimingConfiguration for this cell', "FALLBACK", "cell không có MTC", f"{RRC_C}:1588"),
    (C, r'NR_RRCReestablishmentRequest without UE context', "FALLBACK",
     "CU-CP không còn UE context của C-RNTI cũ", f"{RRC_C}:1600"),
    (C, r'requested Reestablishment without activated AS security', "FALLBACK",
     "UE chưa kích hoạt AS security", f"{RRC_C}:1608"),
    (C, r'shortMAC-I verification failed', "FALLBACK", "shortMAC-I sai", f"{RRC_C}:1620"),
    (C, r'context not valid for re-establishment \(no SRB2/DRB\)', "FALLBACK", "UE chưa có SRB2/DRB", f"{RRC_C}:1629"),
    (C, r'release already commanded by core', "FALLBACK", "AMF đã ra lệnh release UE", f"{RRC_C}:1638"),
    (C, r'RRC Reestablishment Request from different physCellId .* fallback to RRC setup', "FALLBACK",
     "PCI khác trên cùng DU (di chuyển quá nhanh)", f"{RRC_C}:1719"),
    (C, r'Reestablishment: failed to add PCell', "FAIL", "không thêm được PCell", f"{RRC_C}:1738"),
    (C, r'Re-establishment on different DU', "B", "khác DU: release UE ở DU cũ", f"{RRC_C}:1679"),
    (C, r'handover for UE \d+/RNTI \w+ failed, rollback to original cell', "C",
     "re-establish về cell nguồn sau handover hỏng", f"{RRC_C}:1652"),
]

# Lý do fallback mà fallback_rrc_setup KHÔNG gửi NGAP UEContextReleaseRequest (rrc_gNB.c:1762: chỉ gửi khi còn
# context cũ và AMF chưa ra lệnh release).
NO_NGAP_RELEASE = ("CU-CP không còn UE context", "AMF đã ra lệnh release UE")

RX_UL_FAIL = r'UE (\w{4}): Detected UL Failure on PUSCH after (\d+) PUSCH DTX'


# ==================================================================================================
# 6. PACKET PARSER FRAMEWORK (một handler cho mỗi bản tin)
# ==================================================================================================

class PacketParserFramework:
    """Mỗi handler nhận (session, result), thu bằng chứng và kết luận. Chỉ dùng log gNB (DU, CU-CP, CU-UP).
    Bản tin giữa hai node gNB (F1AP, E1AP, F1-U) cần cả hai phía; bản tin Uu và NGAP chỉ có phía gNB, và được
    xác nhận bằng bản tin phản hồi (REPLIES)."""

    # ---------------------------------------------------------------- Step 1: DU mất UE cũ
    @staticmethod
    def du_ul_failure(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        if S.ul_fail is not None:
            hit = S.ul_fail
        else:
            hit = S.find(DO, rf'UE ({rx_rnti(c.old_rnti)}): Detected UL Failure on PUSCH after (\d+) PUSCH DTX',
                         S.t_ref - UL_FAIL_LOOKBACK, S.t_ref + TOL, last=True)
        if hit is None:
            return r.skip("DU không in 'Detected UL Failure' cho C-RNTI cũ trước t_req: UE re-establish khi DU chưa "
                          "đếm đủ PUSCH DTX (ví dụ lỗi RLC ở UE)")
        r.need("PROC", "DU MAC: Detected UL Failure on PUSCH (ngừng lập lịch UE cũ)", DO, hit)
        c.mark("t_ul_fail", hit.t)
        r.details.update(rnti=hx(c.old_rnti), dtx=int(hit.g(2)), du=LOG_FILES[hit.rec.source])
        t_end = S.t_ref + TOL if S.anchor else S.t_end
        rel = S.find(DO, rf'UE {rx_rnti(c.old_rnti)}: request release after UL failure timer expiry', hit.t, t_end)
        if r.opt("PROC", "DU MAC: hết timer UL failure, xin CU-CP release UE cũ", rel):
            S.context_notes.append(("DU hết timer UL failure, xin CU-CP release UE cũ (F1 UEContextReleaseRequest)", rel))
        drop = S.find(DO, rf'UE {rx_rnti(c.old_rnti)}: no answer for release request, dropping UE', hit.t, t_end)
        if r.opt("PROC", "DU MAC: CU-CP không trả lời, DU tự xóa UE cũ", drop):
            S.context_notes.append(("CU-CP không trả lời yêu cầu release, DU tự xóa UE cũ", drop))

    # ---------------------------------------------------------------- Step 2: RA Msg1, Msg2
    @staticmethod
    def msg1_prach(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        if S.anchor is None:
            # Phiên chỉ có UL failure: UE không gửi RRCReestablishmentRequest với C-RNTI cũ.
            t_fail = S.ul_fail.t
            if S.log_ended(DO, t_fail, max(INCOMPLETE_GAP, NO_REEST_WAIT)):
                r.missing.append(("RECV", f"CU-CP: Reestablishment ... req C-RNTI {hx(c.old_rnti)} "
                                          f"(chờ {NO_REEST_WAIT:.0f} s sau UL failure)", C))
                return
            setup = S.find(C, r'Received RRCSetupRequest on UL-CCCH-Message \(UE rnti (\w+)\)', t_fail, S.t_end)
            if setup is not None:
                S.context_notes.append((f"sau UL failure có RRCSetupRequest mới (RNTI {setup.g(1)}, "
                                        f"+{setup.t - t_fail:.1f} s): một UE kết nối lại từ đầu; nối với UE cũ "
                                        "bằng log gNB thì cần xác minh", setup))
            return r.block(f"CU-CP không nhận RRCReestablishmentRequest với C-RNTI {hx(c.old_rnti)} trong "
                           f"{NO_REEST_WAIT:.0f} s sau UL failure và DU không thấy UE quay lại bằng RA C-RNTI: UE "
                           "không re-establish (từ phía gNB không phân biệt được T311 hết, UE đi cell khác hay tắt)",
                           outcome=Outcome.NO_REEST, ref=f"{ULSCH_C}:1063")
        t_req = S.anchor.t
        du_rx = r'(\d+\.\s*\d+) UE RA-RNTI (\w+) TC-RNTI (\w+): initiating RA procedure for RAPID (\d+)'
        du = S.find(D, du_rx, t_req - 5.0, t_req + TOL, last=True, pred=lambda m, rec: int(m.group(3), 16) == c.new_rnti)
        r.need("RECV", "DU MAC: nhận preamble, cấp TC-RNTI (= RNTI mới)", D, du)
        if du is None:
            return
        c.rapid = int(du.g(4))
        phy = S.find(D, rf'Initiating RA procedure with preamble {c.rapid}\b', du.t - 0.05, du.t + TOL, last=True)
        r.opt("RECV", "DU PHY: phát hiện PRACH", phy)
        r.details.update(rapid=c.rapid, tc_rnti=hx(c.new_rnti), frame_slot=re.sub(r'\s+', '', du.g(1)))

    @staticmethod
    def msg2_rar(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(2, "RECV")
        du = S.find(D, rf'UE {rx_rnti(c.new_rnti)}: (\S+) Generating RA-Msg2 DCI, RA RNTI 0x(\w+).*'
                       rf'preamble_index\(RAPID\) {c.rapid}\b', t0 - TOL, t0 + 1.0)
        r.need("SEND", "DU MAC: Generating RA-Msg2 DCI (RAR)", D, du)

    # ---------------------------------------------------------------- Step 3: Msg3
    @staticmethod
    def msg3_reest_request(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(3, "SEND")
        du = S.find(D, rf'(\S+) PUSCH with TC_RNTI 0x{rx_rnti(c.new_rnti)} received correctly', t0 - TOL, t0 + 1.0)
        if du is None:
            fail = S.find(D, rf'UE {rx_rnti(c.new_rnti)} RA failed at state (\S+) \((.*)\)', t0 - TOL, t0 + 1.0)
            if fail is not None:
                return r.block(f"DU: RA hỏng ở {fail.g(1)} ({fail.g(2)})", hit=fail, ref=f"{ULSCH_C}:752")
        r.need("RECV", "DU MAC: PUSCH Msg3 với TC-RNTI nhận đúng (UE đã nhận RAR)", D, du)

    @staticmethod
    def ccch_sdu_to_rlc(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(4, "RECV")
        mac = S.find(D, rf'Received SDU for CCCH length (\d+) for UE {rx_rnti(c.new_rnti)}', t0 - TOL, t0 + 0.5)
        r.need("SEND", "DU MAC: SDU CCCH (nr_process_mac_pdu)", D, mac)
        t1 = mac.t if mac else t0
        srb0 = S.find(D, rf'Activated srb0 for UE {c.new_rnti}\b', t1 - TOL, t1 + 0.5)
        r.need("RECV", "DU RLC: Activated srb0 (UE ID thập phân)", D, srb0)
        r.opt("PROC", "DU RLC: Added srb 1", S.find(D, rf'Added srb 1 to UE {c.new_rnti}\b', t1 - TOL, t1 + 0.5))
        if mac is not None:
            r.details["ccch_len"] = int(mac.g(1))

    # ---------------------------------------------------------------- Step 4: F1 Initial UL RRC
    @staticmethod
    def f1_initial_ul_rrc(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(5, "RECV")
        du = S.find(D, r'DU Task Received F1AP_INITIAL_UL_RRC_MESSAGE', t0 - TOL, t0 + 0.5)
        r.need("SEND", "DU F1AP: gửi InitialULRRCMessageTransfer", D, du)
        ts = du.t if du else t0
        cu = S.find_xer(C, ts - TOL, ts + 1.0, root="F1AP-PDU", proc=11, kind="initiatingMessage",
                        direction="DEC", pred=lambda x: x.ie_int(95) == c.new_rnti)
        if cu is not None:
            r.need("RECV", "CU-CP F1AP: XER proc 11 InitialULRRCMessageTransfer (C-RNTI khớp)", C, cu)
            c.du_ue_id = cu.xer.ie_int(41)
            r.details.update(du_ue_id=c.du_ue_id, c_rnti=cu.xer.ie_int(95),
                             du2cu_container=cu.xer.has("DUtoCURRCContainer"))
            r.opt("RECV", "CU-CP: F1AP chuyển InitialULRRCMessageTransfer lên RRC",
                  S.find(C, r'RRC GNB Task Received F1AP_INITIAL_UL_RRC_MESSAGE .*from task TASK_CU_F1',
                         cu.t - TOL, cu.t + 1.0))
        else:
            itti = S.find(C, r'RRC GNB Task Received F1AP_INITIAL_UL_RRC_MESSAGE .*from task TASK_CU_F1',
                          ts - TOL, ts + 1.0)
            r.need("RECV", "CU-CP: F1AP chuyển InitialULRRCMessageTransfer lên RRC (không có XER)", C, itti)
            if itti is not None:
                r.warn("CU-CP không có XER proc 11 (ASN1_debug tắt?): chỉ xác nhận được việc nhận, không kiểm IE")

    @staticmethod
    def rrc_decode_ccch(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(6, "RECV")
        itti = S.find(C, r'RRC GNB Task Received F1AP_INITIAL_UL_RRC_MESSAGE .*from task TASK_CU_F1', t0 - TOL, t0 + 1.0)
        r.need("SEND", "CU-CP F1AP -> RRC (ITTI F1AP_INITIAL_UL_RRC_MESSAGE)", C, itti)
        dec = S.find(C, rf'Decoding CCCH: RNTI {rx_hex(c.new_rnti)}\b, payload_size (\d+)', t0 - TOL, t0 + 1.0)
        r.need("RECV", "CU-CP RRC: Decoding CCCH", C, dec)
        r.opt("PROC", "CU-CP RRC: Received RRCReestablishmentRequest on UL-CCCH",
              S.find(C, rf'Received RRCReestablishmentRequest on UL-CCCH-Message \(UE RNTI {rx_hex(c.new_rnti)}\)',
                     t0 - TOL, t0 + 1.0))

    # ---------------------------------------------------------------- Step 5: CU-CP kiểm tra yêu cầu
    @staticmethod
    def rrc_validate_request(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        r.need("PROC", "CU-CP RRC: Reestablishment RNTI <mới> req C-RNTI <cũ> (t_req)", C, S.anchor)
        r.details.update(old_rnti=hx(c.old_rnti), new_rnti=hx(c.new_rnti), pci=c.pci, cause=c.cause)
        t0 = S.anchor.t
        nxt = S.find(C, r'Reestablishment update key|Create UE context: CU UE ID', t0 - TOL, t0 + 1.0)
        found = S.scan(BR_VALIDATE, t0 - TOL, (nxt.t if nxt else t0 + 1.0) + TOL)
        c.branch = "A"
        if found is not None:
            hit, kind, text, ref = found
            if kind == "DROP":
                return r.block(f"CU-CP bỏ yêu cầu: {text}", hit=hit, outcome=Outcome.DROPPED, ref=ref)
            if kind == "FAIL":
                return r.block(f"CU-CP: {text}", hit=hit, ref=ref)
            if kind == "FALLBACK":
                r.evidence.append(Evidence("PROC", "nhánh fallback", hit.rec))
                S.mode = "fallback"
                c.branch = "FALLBACK"
                c.fallback_reason = text
                return r.fallback(f"fallback RRCSetup: {text}", ref=ref)
            c.branch = kind
            r.evidence.append(Evidence("PROC", f"nhánh {kind}", hit.rec))
            r.details["branch_text"] = text
        other = S.find(C, r'Reestablishment request received \(PCI (\d+)\) and UE was attached to cell (\d+)',
                       t0 - TOL, t0 + 0.5)
        if r.opt("PROC", "CU-CP RRC: request tới cell có PCI khác cell cũ", other):
            c.pci_new = int(other.g(1))
        r.opt("PROC", "CU-CP RRC: khác DU, release DU cũ ngay",
              S.find(C, r'Re-establishment on different DU - releasing old DU immediately', t0 - TOL, t0 + 0.5))
        r.opt("PROC", "CU-CP RRC: Removing SCells from DU", S.find(C, r'Removing SCells from DU', t0 - TOL, t0 + 0.5))
        r.opt("PROC", "CU-CP RRC: Adding new PCell", S.find(C, r'Adding new PCell', t0 - TOL, t0 + 0.5))
        if nxt is None:
            r.missing.append(("PROC", "kết quả kiểm tra: 'Reestablishment update key' hoặc 'Create UE context'", C))
        r.details["branch"] = {"A": "A: cùng DU (cập nhật PCell, giữ context)", "B": "B: khác DU",
                               "C": "C: quay về cell nguồn sau HO hỏng"}.get(c.branch, c.branch)

    @staticmethod
    def f1_release_old_du(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.anchor.t
        r.title = f"F1AP UEContextReleaseCommand tới DU cũ ({LOG_FILES[S.du_old]})"
        if S.du_old == S.du_new:
            r.warn(f"CU-CP báo khác DU nhưng tool chỉ thấy UE cũ ở {LOG_FILES[S.du_old]}")
        cu = S.find(C, r'CU Task Received F1AP_UE_CONTEXT_RELEASE_CMD', t0 - TOL, t0 + 1.0)
        r.need("SEND", "CU-CP F1AP: UEContextReleaseCommand tới DU cũ", C, cu)
        ts = cu.t if cu else t0
        du = S.find_xer(DO, ts - TOL, None, root="F1AP-PDU", proc=6, kind="initiatingMessage", direction="DEC",
                        pred=lambda x: x.ie_int(41) in (None, c.old_rnti))
        r.need("RECV", f"DU cũ ({LOG_FILES[S.du_old]}): XER proc 6 UEContextReleaseCommand", DO, du)
        if du is not None:
            r.details.update(old_du=LOG_FILES[S.du_old], du_ue_id=du.xer.ie_int(41))
            r.opt("PROC", "DU cũ MAC: Remove NR rnti <cũ>",
                  S.find(DO, rf'Remove NR rnti 0x{rx_rnti(c.old_rnti)}', du.t - TOL, du.t + 0.5))

    @staticmethod
    def _f1_release_complete(S: ProcedureSession, r: MessageResult, du_src, t0: float, du_ue_id: Optional[int]):
        du = S.find(du_src, r'DU Task Received F1AP_UE_CONTEXT_RELEASE_COMPLETE', t0 - TOL, t0 + 1.0)
        r.need("SEND", "DU F1AP: DU Task Received F1AP_UE_CONTEXT_RELEASE_COMPLETE", du_src, du)
        ts = du.t if du else t0
        cu = S.find_xer(C, ts - TOL, ts + 1.0, root="F1AP-PDU", proc=6, kind="successfulOutcome", direction="DEC",
                        pred=lambda x: du_ue_id is None or x.ie_int(41) in (None, du_ue_id))
        if cu is not None:
            r.need("RECV", "CU-CP F1AP: XER proc 6 UEContextReleaseComplete", C, cu)
            r.opt("RECV", "CU-CP: F1AP_UE_CONTEXT_RELEASE_COMPLETE tới RRC",
                  S.find(C, r'RRC GNB Task Received F1AP_UE_CONTEXT_RELEASE_COMPLETE', cu.t - TOL, cu.t + 1.0))
        else:
            r.need("RECV", "CU-CP: F1AP_UE_CONTEXT_RELEASE_COMPLETE tới RRC (không có XER)", C,
                   S.find(C, r'RRC GNB Task Received F1AP_UE_CONTEXT_RELEASE_COMPLETE', ts - TOL, ts + 1.0))
        return cu

    @staticmethod
    def f1_release_complete_old_du(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        r.title = f"F1AP UEContextReleaseComplete từ DU cũ ({LOG_FILES[S.du_old]})"
        t0 = S.rt(21, "RECV") or S.anchor.t
        PacketParserFramework._f1_release_complete(S, r, DO, t0, c.old_rnti)

    # ---------------------------------------------------------------- Step 6: fallback, AMF release UE cũ
    @staticmethod
    def ngap_release_request(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        if (c.fallback_reason or "").startswith(NO_NGAP_RELEASE):
            note = S.find(C, r'Received message NGAP_UE_CONTEXT_RELEASE_REQ', S.anchor.t - 60.0, S.anchor.t)
            if note is not None:
                S.context_notes.append(("UE cũ đã bị release qua NGAP trước t_req (UEContextReleaseRequest -> "
                                        "Command -> Complete), nên CU-CP không còn context để re-establish", note))
            return r.skip(f"fallback_rrc_setup chỉ gửi NGAP UEContextReleaseRequest khi còn context cũ chưa bị AMF "
                          f"release ({RRC_C}:1762); ở đây: {c.fallback_reason}")
        t0 = S.anchor.t
        req = S.find(C, r'Received message NGAP_UE_CONTEXT_RELEASE_REQ', t0 - TOL, t0 + 1.0)
        r.need("SEND", "CU-CP NGAP: nhận yêu cầu release từ RRC (NGAP_UE_CONTEXT_RELEASE_REQ)", C, req)
        ts = req.t if req else t0
        xer = S.find_xer(C, ts - TOL, ts + 0.5, root="NGAP-PDU", proc=42, kind="initiatingMessage")
        r.need("SEND", "CU-CP NGAP: XER proc 42 UEContextReleaseRequest gửi AMF", C, xer)
        if xer is not None:
            r.details.update(amf_ue_ngap_id=xer.xer.ie_tag_int("AMF-UE-NGAP-ID"),
                             ran_ue_ngap_id=xer.xer.ie_tag_int("RAN-UE-NGAP-ID"))

    @staticmethod
    def _chain_skip(S: ProcedureSession, r: MessageResult) -> bool:
        if S.r(9) is not None and S.r(9).status == FlowStatus.SKIPPED:
            r.skip("không có NGAP UEContextReleaseRequest (#9) trong phiên")
            return True
        return False

    @staticmethod
    def ngap_release_command(S: ProcedureSession, r: MessageResult):
        if PacketParserFramework._chain_skip(S, r):
            return
        t0 = S.rt(9, "SEND")
        cmd = S.find(C, r'RRC GNB Task Received NGAP_UE_CONTEXT_RELEASE_COMMAND .*from task TASK_NGAP', t0, t0 + 5.0)
        r.need("RECV", "CU-CP RRC: nhận NGAP_UE_CONTEXT_RELEASE_COMMAND (phản hồi của AMF)", C, cmd)
        if cmd is not None:
            sctp = S.find(C, r'Received message SCTP_DATA_IND', t0, cmd.t + TOL, last=True)
            r.opt("RECV", "CU-CP NGAP: SCTP_DATA_IND từ AMF", sctp)
            r.opt("PROC", "CU-CP RRC: Send RRC Release cho UE cũ",
                  S.find(C, r'Send RRC Release', cmd.t - TOL, cmd.t + 0.5))

    @staticmethod
    def f1_release_old_ue(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        if PacketParserFramework._chain_skip(S, r):
            return
        t0 = S.rt(10, "RECV")
        cu = S.find(C, r'CU Task Received F1AP_UE_CONTEXT_RELEASE_CMD', t0 - TOL, t0 + 1.0)
        r.need("SEND", "CU-CP F1AP: UEContextReleaseCommand (UE cũ)", C, cu)
        ts = cu.t if cu else t0
        du = S.find_xer(DO, ts - TOL, ts + 1.0, root="F1AP-PDU", proc=6, kind="initiatingMessage", direction="DEC")
        r.need("RECV", f"DU ({LOG_FILES[S.du_old]}): XER proc 6 UEContextReleaseCommand", DO, du)
        if du is not None:
            r.opt("PROC", "DU MAC: Remove NR rnti <cũ>",
                  S.find(DO, rf'Remove NR rnti 0x{rx_rnti(c.old_rnti)}', du.t - TOL, du.t + 0.5))

    @staticmethod
    def f1_release_complete_old_ue(S: ProcedureSession, r: MessageResult):
        if PacketParserFramework._chain_skip(S, r):
            return
        t0 = S.rt(11, "RECV")
        PacketParserFramework._f1_release_complete(S, r, DO, t0, None)

    @staticmethod
    def ngap_release_complete(S: ProcedureSession, r: MessageResult):
        if PacketParserFramework._chain_skip(S, r):
            return
        t0 = S.rt(12, "RECV") or S.rt(10, "RECV")
        req = S.find(C, r'Received message NGAP_UE_CONTEXT_RELEASE_COMPLETE', t0 - TOL, t0 + 1.0)
        r.need("SEND", "CU-CP NGAP: nhận NGAP_UE_CONTEXT_RELEASE_COMPLETE từ RRC", C, req)
        ts = req.t if req else t0
        xer = S.find_xer(C, ts - TOL, ts + 0.5, root="NGAP-PDU", proc=41, kind="successfulOutcome")
        r.need("SEND", "CU-CP NGAP: XER proc 41 UEContextReleaseComplete gửi AMF", C, xer)
        r.opt("PROC", "CU-CP RRC: Remove UE context",
              S.find(C, r'Remove UE context', t0 - TOL, ts + TOL))

    @staticmethod
    def e1_release_command(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        if PacketParserFramework._chain_skip(S, r):
            return
        if c.fallback_reason == "UE chưa có SRB2/DRB":
            return r.skip("UE cũ không có DRB nên không có bearer ở CU-UP để release")
        t0 = S.rt(10, "RECV")
        cu = S.find(C, r'CUCP received E1AP_BEARER_CONTEXT_RELEASE_CMD', t0 - TOL, t0 + 1.0)
        r.need("SEND", "CU-CP E1AP: BearerContextReleaseCommand", C, cu)
        ts = cu.t if cu else t0
        up = S.find(P, r'e1_bearer_release_cmd|releasing UE (\d+)', ts - TOL, ts + 1.0)
        r.need("RECV", "CU-UP E1AP: e1_bearer_release_cmd (releasing UE)", P, up)

    @staticmethod
    def e1_release_complete(S: ProcedureSession, r: MessageResult):
        if S.r(14).status == FlowStatus.SKIPPED:
            return r.skip(S.r(14).reason)
        t0 = S.rt(14, "RECV")
        up = S.find(P, r'e1apCUUP_send_BEARER_CONTEXT_RELEASE_COMPLETE', t0 - TOL, t0 + 0.5)
        r.need("SEND", "CU-UP E1AP: gửi BearerContextReleaseComplete", P, up)
        ts = up.t if up else t0
        cu = S.find(C, r'received bearer release complete', ts - TOL, ts + 1.0)
        r.need("RECV", "CU-CP RRC: received bearer release complete", C, cu)

    # ---------------------------------------------------------------- Step 7: fallback RRCSetup
    @staticmethod
    def f1_dl_rrc_setup(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.anchor.t
        create = S.find(C, rf'Create UE context: CU UE ID (\d+) DU UE ID (\d+) \(rnti: {rx_hex(c.new_rnti)}\b',
                        t0 - TOL, t0 + 1.0)
        r.opt("PROC", "CU-CP RRC: tạo UE context mới", create)
        setup = S.find(C, r'Send RRC Setup', t0 - TOL, t0 + 1.0)
        r.need("SEND", "CU-CP RRC: Send RRC Setup", C, setup)
        ts = setup.t if setup else t0
        send = S.find(C, r'CU send DL_RRC_MESSAGE_TRANSFER', ts - TOL, ts + 0.5)
        r.need("SEND", "CU-CP F1AP: CU send DL_RRC_MESSAGE_TRANSFER", C, send)
        t_s = send.t if send else ts
        du = S.find_xer(D, t_s - TOL, S.until_next(C, r'CU send DL_RRC_MESSAGE_TRANSFER', t_s), root="F1AP-PDU",
                        proc=12, kind="initiatingMessage", direction="DEC", pred=lambda x: x.ie_int(41) == c.new_rnti)
        r.need("RECV", "DU F1AP: XER proc 12 DLRRCMessageTransfer (RRCSetup)", D, du)
        if create is not None:
            c.cu_ue_id = int(create.g(1))

    @staticmethod
    def msg4_rrc_setup(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(16, "RECV")
        du = S.find(D, rf'UE {rx_rnti(c.new_rnti)} Generate Msg4: feedback at\s+(\d+\.\s*\d+), payload (\d+) bytes', t0 - TOL, t0 + 2.0)
        r.need("SEND", "DU MAC: Msg4 mang RRCSetup", D, du)
        ts = du.t if du else t0
        ack = S.find(D, rf'UE {rx_rnti(c.new_rnti)}: Received Ack of Msg4\. CBRA procedure succeeded', ts - TOL, ts + 2.0)
        r.need("PROC", "DU MAC: Received Ack of Msg4 (HARQ ACK của UE)", D, ack)

    @staticmethod
    def _uu_ul_srb1(S: ProcedureSession, r: MessageResult, t0: float, what: str, wait: float = 3.0):
        c = S.ctx
        du = S.find(D, rf'Delivering SDU \(ue_id {c.new_rnti} is_srb 1 rb_id 1\) size (\d+)', t0 - TOL, t0 + wait)
        r.need("RECV", f"DU RLC: Delivering SDU SRB1 ({what})", D, du)
        if du is not None:
            r.details["sdu_size"] = int(du.g(1))

    @staticmethod
    def uu_rrc_setup_complete(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._uu_ul_srb1(S, r, S.rt(17, "SEND"), "RRCSetupComplete")

    @staticmethod
    def f1_ul_rrc_setup_complete(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._f1_ul_rrc(S, r, S.rt(18, "RECV"), "RRCSetupComplete")

    @staticmethod
    def rrc_setup_complete(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(19, "RECV")
        rrc = S.find(C, rf'\[UL\] \(cellID \w+, UE ID (\d+) RNTI {rx_hex(c.new_rnti)}\) Received RRCSetupComplete',
                     t0 - TOL, t0 + 0.5)
        r.need("RECV", "CU-CP RRC: Received RRCSetupComplete (RRC_CONNECTED reached)", C, rrc)
        xer = S.find_xer(C, t0 - TOL, (rrc.t if rrc else t0 + 0.5) + TOL, root="UL-DCCH-Message",
                         rrc_msg="rrcSetupComplete")
        r.opt("PROC", "XER UL-DCCH rrcSetupComplete", xer)
        if rrc is not None:
            c.mark("t_setup", rrc.t)

    # ---------------------------------------------------------------- Step 8: RRCReestablishment
    @staticmethod
    def rrc_generate_reestablishment(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.anchor.t
        key = S.find(C, r'Reestablishment update key pci=(\d+), earfcn_dl=(\d+)', t0 - TOL, t0 + 1.0)
        r.need("PROC", "CU-CP RRC: dẫn xuất K_gNB* (pci, earfcn_dl)", C, key)
        send = S.find(C, rf'Send RRCReestablishment \[(\d+) bytes\] to RNTI {rx_hex(c.new_rnti)}\b', t0 - TOL, t0 + 1.0)
        r.need("PROC", "CU-CP RRC: Send RRCReestablishment", C, send)
        xer = S.find_xer(C, t0 - TOL, (send.t if send else t0 + 1.0) + TOL, root="DL-DCCH-Message",
                         rrc_msg="rrcReestablishment")
        if r.opt("PROC", "XER DL-DCCH rrcReestablishment", xer):
            c.xid_reest = xer.xer.xid
        if key is not None:
            r.details.update(pci=int(key.g(1)), earfcn_dl=int(key.g(2)))
        if send is not None:
            r.details["bytes"] = int(send.g(1))
        r.details["xid"] = c.xid_reest

    @staticmethod
    def pdcp_srb1_reestablish(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(23) or S.anchor.t
        sec = S.find(C, rf'Set PDCP security UE (\d+) RNTI {rx_hex(c.new_rnti)} nea (\d+) nia (\d+)', t0 - TOL, t0 + 1.0)
        r.need("SEND", "CU-CP RRC: Set PDCP security (nea/nia mới)", C, sec)
        ts = sec.t if sec else t0
        bad = S.find(C, r'cannot re-establish SRB 1', ts - TOL, ts + 0.5)
        if bad is not None:
            return r.block("PDCP không tìm thấy SRB1", hit=bad, ref="openair2/LAYER2/nr_pdcp/nr_pdcp_oai_api.c:963")
        ok = S.find(C, r'SRB 1 re-established', ts - TOL, ts + 0.5)
        r.need("RECV", "CU-CP PDCP: SRB 1 re-established", C, ok)
        r.opt("PROC", "CU-CP PDCP: nr_pdcp_data_req_srb", S.find(C, r'nr_pdcp_data_req_srb\(\) called', ts - TOL, ts + 0.5))
        if sec is not None:
            c.cu_ue_id = int(sec.g(1))
            r.details.update(cu_ue_id=c.cu_ue_id, nea=int(sec.g(2)), nia=int(sec.g(3)))

    # ---------------------------------------------------------------- Step 9: F1 DL RRC, DU gộp UE cũ
    @staticmethod
    def f1_dl_rrc_reestablishment(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(24, "RECV") or S.anchor.t
        task = S.find(C, r'CU Task Received F1AP_DL_RRC_MESSAGE', t0 - TOL, t0 + 0.5)
        r.need("SEND", "CU-CP F1AP: CU Task Received F1AP_DL_RRC_MESSAGE", C, task)
        ts = task.t if task else t0
        send = S.find(C, r'CU send DL_RRC_MESSAGE_TRANSFER', ts - TOL, ts + 0.5)
        r.need("SEND", "CU-CP F1AP: CU send DL_RRC_MESSAGE_TRANSFER", C, send)
        ts = send.t if send else ts
        t1 = S.until_next(C, r'CU send DL_RRC_MESSAGE_TRANSFER', ts)
        du = S.find_xer(D, ts - TOL, t1, root="F1AP-PDU", proc=12, kind="initiatingMessage", direction="DEC",
                        pred=lambda x: x.ie_int(41) == c.new_rnti)
        if du is None:
            generic = S.find(D, r'DU Task Received SCTP_DATA_IND', ts - TOL, t1)
            if generic is not None:
                r.details["du_sctp_line"] = generic.rec.where
                r.missing.append(("RECV", "DU F1AP: XER proc 12 DLRRCMessageTransfer (DU chỉ in 'SCTP_DATA_IND' + "
                                          "'Calling handler', không tên bản tin, không ID: cần ASN1_debug)", D))
                return
        r.need("RECV", "DU F1AP: XER proc 12 DLRRCMessageTransfer (gNB-DU-UE-F1AP-ID mới)", D, du)
        if du is None:
            return
        old = du.xer.ie_int(47)
        c.old_du_ue_id = old
        r.details.update(cu_ue_id=du.xer.ie_int(40), du_ue_id=du.xer.ie_int(41), old_du_ue_id=old,
                         srb=du.xer.ie_int(64))
        if old is None:
            return r.block("DLRRCMessageTransfer không có oldgNB-DU-UE-F1AP-ID (IE 47): DU sẽ không gộp context UE cũ",
                           ref=f"{MAC_DL}:1233 dl_rrc_message_transfer()")
        if old != c.old_rnti:
            r.warn(f"oldgNB-DU-UE-F1AP-ID {old} khác C-RNTI cũ {c.old_rnti}")

    @staticmethod
    def du_mac_reestablishment(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(25, "RECV")
        bad = S.find(D, rf"couldn't find UE with RNTI {rx_rnti(c.new_rnti)}", t0 - TOL, t0 + 0.5)
        if bad is not None:
            return r.block("DU không tìm thấy UE mới, bỏ DL RRC Message Transfer", hit=bad, ref=f"{MAC_DL}:1141")
        gone = S.find(D, r'old gNB-DU UE F1AP ID (\w+) has no matching UE-associated F1-connection', t0 - TOL, t0 + 0.5)
        if gone is not None:
            c.old_gone = True
            r.need("RECV", "DU: UE cũ không còn F1 connection", D, gone)
            r.warn("UE cũ đã bị xóa ở DU trước khi re-establish: DU không có gì để gộp", ref=f"{MAC_DL}:1151")
            return
        pend = S.find(D, r'reestablishment while other reestablishment still pending', t0 - TOL, t0 + 0.5)
        if pend is not None:
            r.warn("re-establishment chồng lên lần trước còn treo", pend, ref=f"{MAC_DL}:1211")
        rm = S.find(D, rf'Remove NR rnti 0x{rx_rnti(c.old_rnti)}', t0 - TOL, t0 + 0.5)
        r.need("RECV", "DU MAC: Remove NR rnti <cũ> (process_reestablishment)", D, rm)

    @staticmethod
    def du_new_without_old_ue(S: ProcedureSession, r: MessageResult):
        """Khác cell, khác DU: DLRRCMessageTransfer mang oldgNB-DU-UE-F1AP-ID của DU cũ; DU mới chưa từng giữ UE đó
        nên process_reestablishment chỉ ghi log. DU mới giữ RLC tạo từ Msg3; tunnel F1-U tạo khi có UEContextSetup."""
        c = S.ctx
        t0 = S.rt(25, "RECV")
        bad = S.find(D, rf"couldn't find UE with RNTI {rx_rnti(c.new_rnti)}", t0 - TOL, t0 + 0.5)
        if bad is not None:
            return r.block("DU không tìm thấy UE mới, bỏ DL RRC Message Transfer", hit=bad, ref=f"{MAC_DL}:1141")
        gone = S.find(D, r'old gNB-DU UE F1AP ID (\w+) has no matching UE-associated F1-connection', t0 - TOL, t0 + 0.5)
        r.need("RECV", f"DU mới ({LOG_FILES[S.du_new]}): old gNB-DU UE F1AP ID không có F1 connection", D, gone)
        r.details["note"] = ("DU mới chưa từng giữ UE cũ, process_reestablishment chỉ ghi log; UE cũ đã được release ở "
                             "DU cũ (#21, #22)")

    @staticmethod
    def rlc_update_ue_id(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        if c.old_gone:
            return r.skip("UE cũ không còn ở DU (bản tin trước), không có RLC cũ để chuyển")
        t0 = S.rt(26) or S.rt(25, "RECV")
        bad = S.find(D, rf'Cannot find RLC entity for UE {c.old_rnti}\b', t0 - TOL, t0 + 0.5)
        if bad is not None:
            return r.block("RLC không có entity của UE cũ", hit=bad, ref="openair2/LAYER2/nr_rlc/nr_rlc_oai_api.c:1098")
        upd = S.find(D, rf'Update old UE ID {c.old_rnti} context to ID {c.new_rnti}\b', t0 - TOL, t0 + 0.5)
        r.need("SEND", "DU RLC: Update old UE ID <cũ> context to ID <mới> (thập phân)", D, upd)
        ts = upd.t if upd else t0
        srb1 = S.find(D, r'Re-establish RLC for SRB 1', ts - TOL, ts + 0.5)
        r.need("RECV", "DU RLC: Re-establish RLC for SRB 1", D, srb1)

    @staticmethod
    def gtpu_update_ue_id(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        if c.old_gone:
            return r.skip("UE cũ không còn ở DU, không có tunnel F1-U cũ để chuyển")
        t0 = S.rt(27) or S.rt(25, "RECV")
        upd = S.find(D, rf'Updated tunnels from UEid {rx_hex(c.old_rnti)} to UEid {rx_hex(c.new_rnti)}\b', t0 - TOL, t0 + 0.5)
        if upd is None:
            none = S.find(D, rf'Update GTP tunnels for UEid: {rx_hex(c.old_rnti)}, but no tunnel exits', t0 - TOL, t0 + 0.5)
            if none is not None:
                r.need("PROC", "DU GTP-U: UE cũ không có tunnel F1-U để chuyển", D, none)
                return r.warn("DU không có tunnel F1-U của UE cũ (UE cũ chưa có DRB?): không có gì để chuyển",
                              ref=f"{GTP}:898")
        r.need("PROC", "DU GTP-U: Updated tunnels from UEid <cũ> to <mới>", D, upd)

    # ---------------------------------------------------------------- Step 10: Msg4
    @staticmethod
    def msg4_rrc_reestablishment(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(25, "RECV")
        # OAI in "feedback at %4d.%2d" (gNB_scheduler_RA.c:2196): slot < 10 có khoảng trắng đệm, ví dụ "618. 7"
        du = S.find(D, rf'UE {rx_rnti(c.new_rnti)} Generate Msg4: feedback at\s+(\d+\.\s*\d+), payload (\d+) bytes', t0 - TOL, t0 + 2.0)
        r.need("SEND", "DU MAC: Generate Msg4 (contention resolution + RRCReestablishment)", D, du)
        ts = du.t if du else t0
        ack = S.find(D, rf'UE {rx_rnti(c.new_rnti)}: Received Ack of Msg4\. CBRA procedure succeeded', ts - TOL, ts + 2.0)
        r.need("PROC", "DU MAC: Received Ack of Msg4 (HARQ ACK của UE)", D, ack)
        if du is not None:
            r.details["payload_bytes"] = int(du.g(2))

    # ---------------------------------------------------------------- Step 11: RRCReestablishmentComplete
    @staticmethod
    def ra_crnti_mac_ce(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(30, "PROC") or S.rt(30)
        ce = S.find(D, rf'Received a MAC CE for C-RNTI with {rx_rnti(c.new_rnti)}', t0 - TOL, t0 + 2.0)
        if ce is None:
            return r.skip("UE không chạy RA với MAC CE C-RNTI (đã có grant UL)")
        r.need("RECV", "DU MAC: Received a MAC CE for C-RNTI (Msg3 của RA xin grant UL)", D, ce)
        bad = S.find(D, rf'No UE found with C-RNTI {rx_rnti(c.new_rnti)}', ce.t - TOL, ce.t + 0.5)
        if bad is not None:
            return r.block("DU không tìm thấy UE theo C-RNTI", hit=bad, ref=f"{ULSCH_C}:912")
        done = S.find(D, rf'RA with C-RNTI {rx_rnti(c.new_rnti)} complete', ce.t - TOL, ce.t + 0.5)
        r.need("SEND", "DU MAC: RA with C-RNTI complete (cấp grant UL cho C-RNTI)", D, done)

    @staticmethod
    def uu_reestablishment_complete(S: ProcedureSession, r: MessageResult):
        t0 = S.rt(31, "SEND") or S.rt(30, "PROC") or S.rt(30)
        PacketParserFramework._uu_ul_srb1(S, r, t0, "RRCReestablishmentComplete")

    @staticmethod
    def _f1_ul_rrc(S: ProcedureSession, r: MessageResult, t0: float, what: str):
        c = S.ctx
        task = r'DU Task Received F1AP_UL_RRC_MESSAGE'
        expected = S.r(50).details.get("sdu_size") if r.msg_def.msg_id == 51 else None
        if expected is not None:
            # Thread F1 có thể xử lý nhiều gói SRB1 trong 3 ms dung sai.
            size = S.find(D, rf'size ({expected}) UE RNTI {rx_rnti(c.new_rnti)} in SRB (1)\b', t0, t0 + 0.5)
            du = S.find(D, task, t0, size.t if size else t0 + 0.5, last=bool(size))
        else:
            du = S.find(D, task, t0 - TOL, t0 + 0.5)
            ts = du.t if du else t0
            size = S.find(D, rf'size (\d+) UE RNTI {rx_rnti(c.new_rnti)} in SRB (\d+)', ts - TOL, ts + 0.5)
        r.need("SEND", "DU F1AP: DU Task Received F1AP_UL_RRC_MESSAGE", D, du)
        ts = du.t if du else t0
        if expected is not None:
            r.need("SEND", f"DU F1AP: size {expected}, RNTI và SRB1 của #50", D, size)
        else:
            r.opt("SEND", "DU F1AP: size/RNTI/SRB", size)
        t1 = S.until_next(D, r'DU Task Received F1AP_UL_RRC_MESSAGE', ts, 1.0)
        ind = None
        if size is not None:
            # DU có thể gửi bản UL kế tiếp (ví dụ MeasurementReport khi có cell lân cận) trước khi CU-CP nhận bản
            # này: ghép theo SRB + kích thước ở CU-CP thay vì chặn ở lần gửi kế tiếp của DU.
            ue = rf'\[UE {c.cu_ue_id}\] ' if expected and c.cu_ue_id is not None else ''
            ind = S.find(C, ue + rf'calling pdcp_data_ind for SRB {size.g(2)} with size {size.g(1)}\b', ts - TOL, ts + 1.0)
            if ind is not None:
                # XER và CU_handle_UL_RRC_MESSAGE_TRANSFER in ngay trước dòng pdcp_data_ind của chính bản tin đó
                cu = S.find_xer(C, ts - TOL, ind.t, root="F1AP-PDU", proc=13, kind="initiatingMessage",
                                direction="DEC", last=True)
                handler = S.find(C, r'CU_handle_UL_RRC_MESSAGE_TRANSFER', (cu.t if cu else ts) - TOL, ind.t, last=True)
                r.opt("RECV", "CU-CP F1AP: pdcp_data_ind cùng SRB và kích thước", ind)
        if ind is None:
            cu = S.find_xer(C, ts - TOL, t1, root="F1AP-PDU", proc=13, kind="initiatingMessage", direction="DEC",
                            pred=lambda x: x.ie_int(41) == c.new_rnti)
            handler = S.find(C, r'CU_handle_UL_RRC_MESSAGE_TRANSFER', (cu.t if cu else ts) - TOL, t1)
        if expected and ind is None:
            r.need("RECV", "CU-CP F1AP: pdcp_data_ind đúng UE, SRB1 và kích thước #50", C, None)
        if cu is not None:
            r.need("RECV", f"CU-CP F1AP: XER proc 13 ULRRCMessageTransfer ({what})", C, cu)
            r.opt("RECV", "CU-CP F1AP: CU_handle_UL_RRC_MESSAGE_TRANSFER", handler)
            r.details.update(cu_ue_id=cu.xer.ie_int(40), du_ue_id=cu.xer.ie_int(41), srb=cu.xer.ie_int(64))
            if ind is not None:
                for key, value in (("cu_ue_id", c.cu_ue_id), ("du_ue_id", c.new_rnti), ("srb", int(size.g(2)))):
                    if value is not None and r.details[key] not in (None, value):
                        return r.block(f"F1AP {key}={r.details[key]} khác giá trị chờ {value}", hit=cu)
                container = re.search(r'<RRCContainer>([\s0-9A-Fa-f]+)</RRCContainer>', cu.xer.text)
                if container and len(re.sub(r'\s', '', container[1])) != 2 * int(size.g(1)):
                    return r.block("Kích thước RRCContainer khác SDU SRB1", hit=cu)
        else:
            r.need("RECV", "CU-CP F1AP: CU_handle_UL_RRC_MESSAGE_TRANSFER (không có XER)", C, handler)
        if size is not None:
            r.details["size"] = int(size.g(1))

    @staticmethod
    def f1_ul_rrc_reest_complete(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._f1_ul_rrc(S, r, S.rt(32, "RECV"), "RRCReestablishmentComplete")

    @staticmethod
    def rrc_reestablishment_complete(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(33, "RECV")
        ind = next((Hit(e.rec) for e in S.r(33).ev("RECV") if "calling pdcp_data_ind" in e.rec.msg), None)
        if ind is None:
            ind = S.find(C, rf'\[UE {c.cu_ue_id}\] calling pdcp_data_ind for SRB 1', t0 - TOL, t0 + 0.5)
        r.need("SEND", "CU-CP F1AP -> PDCP: pdcp_data_ind SRB1", C, ind)
        ts = ind.t if ind else t0
        rrc = S.find(C, rf'\[UL\] \(cellID \w+, UE ID {c.cu_ue_id} RNTI {rx_hex(c.new_rnti)}\) Received RRCReestablishmentComplete',
                     ts - TOL, ts + 0.5)
        r.need("RECV", "CU-CP RRC: Received RRCReestablishmentComplete (t_rrc)", C, rrc)
        xer = S.find_xer(C, ts - TOL, (rrc.t if rrc else ts + 0.5) + TOL, root="UL-DCCH-Message",
                         rrc_msg="rrcReestablishmentComplete")
        r.opt("PROC", "XER UL-DCCH rrcReestablishmentComplete", xer)
        r.opt("PROC", "CU-CP RRC: Processing NR_RRCReestablishmentComplete",
              S.find(C, r'Processing NR_RRCReestablishmentComplete', ts - TOL, ts + 0.5))
        if xer is not None:
            r.details["xid"] = xer.xer.xid
            if c.xid_reest is not None and xer.xer.xid != c.xid_reest:
                return r.block(f"xid của Complete ({xer.xer.xid}) khác RRCReestablishment ({c.xid_reest})")
        if rrc is not None:
            c.mark("t_rrc", rrc.t)

    # ---------------------------------------------------------------- Step 15: cùng cell, F1 UE Context Modification
    @staticmethod
    def f1_ue_ctx_mod_query(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = c.t("t_rrc") or S.rt(34)
        cu = S.find(C, r'CU Task Received F1AP_UE_CONTEXT_MODIFICATION_REQ', t0 - TOL, t0 + 0.5)
        r.need("SEND", "CU-CP F1AP: CU Task Received F1AP_UE_CONTEXT_MODIFICATION_REQ", C, cu)
        ts = cu.t if cu else t0
        du = S.find_xer(D, ts - TOL, S.until_next(C, r'CU Task Received F1AP_UE_CONTEXT_MODIFICATION_REQ', ts),
                        root="F1AP-PDU", proc=7, kind="initiatingMessage", direction="DEC",
                        pred=lambda x: x.ie_int(41) == c.new_rnti and x.has("GNB-DUConfigurationQuery"))
        r.need("RECV", "DU F1AP: XER proc 7 UEContextModificationRequest có GNB-DUConfigurationQuery", D, du)

    @staticmethod
    def du_build_cellgroup(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(35, "RECV")
        only = S.find(D, rf'UE {rx_rnti(c.new_rnti)}: re-establishment with only one LCID', t0 - TOL, t0 + 0.5)
        if only is not None:
            return r.block("DU bỏ UE Context Modification Request (chỉ một LCID), không có Response",
                           hit=only, ref=f"{MAC_DL}:894")
        inc = S.find(D, rf'UE {rx_rnti(c.new_rnti)}: include CellGroupConfig in DU to CU transfer IE \(query (\d)\)',
                     t0 - TOL, t0 + 0.5)
        r.need("SEND", "DU MAC: include CellGroupConfig (query 1)", D, inc)
        det = S.find(D, rf'UE {rx_rnti(c.new_rnti)}: Re-establishment detected, setting reestablishRLC flags', t0 - TOL, t0 + 0.5)
        race = S.find(D, r'possible double reestablishment race', t0 - TOL, t0 + 0.5)
        if race is not None:
            r.warn("DU bỏ cập nhật reestablishRLC (double reestablishment race)", race, ref=f"{MAC_DL}:696")
        else:
            r.need("RECV", "DU MAC: Re-establishment detected, setting reestablishRLC flags", D, det)
        bearers = S.find(D, rf'UE {rx_rnti(c.new_rnti)}: CellGroupConfig has (\d+) bearers', t0 - TOL, t0 + 0.5)
        if r.opt("PROC", "DU MAC: CellGroupConfig has N bearers", bearers):
            r.details["bearers"] = int(bearers.g(1))

    @staticmethod
    def _f1_ctx_resp(S: ProcedureSession, r: MessageResult, t0: float, msg: str, proc: int):
        """UEContextModificationResponse (proc 7) hoặc UEContextSetupResponse (proc 5) mang CellGroupConfig."""
        c = S.ctx
        du = S.find(D, rf'DU Task Received F1AP_UE_CONTEXT_{msg}_RESP', t0 - TOL, t0 + 0.5)
        r.need("SEND", f"DU F1AP: DU Task Received F1AP_UE_CONTEXT_{msg}_RESP", D, du)
        ts = du.t if du else t0
        t1 = S.until_next(D, rf'DU Task Received F1AP_UE_CONTEXT_{msg}_RESP', ts, 1.0)
        cu = S.find_xer(C, ts - TOL, t1, root="F1AP-PDU", proc=proc, kind="successfulOutcome", direction="DEC",
                        pred=lambda x: x.ie_int(41) == c.new_rnti)
        if cu is not None:
            r.need("RECV", f"CU-CP F1AP: XER proc {proc} {cu.xer.name}", C, cu)
            r.details["has_cellGroupConfig"] = cu.xer.has("cellGroupConfig")
        else:
            itti = S.find(C, rf'RRC GNB Task Received F1AP_UE_CONTEXT_{msg}_RESP', ts - TOL, t1)
            r.need("RECV", f"CU-CP: F1AP_UE_CONTEXT_{msg}_RESP tới RRC (không có XER)", C, itti)
        tr = (cu.t if cu else ts)
        for pattern, text, ref in (
                (r'ignore empty CellGroupConfig in UEContextModificationResponse', "Response không có CellGroupConfig",
                 f"{RRC_C}:3074"),
                (r'Failed to decode CellGroupConfig for re-establishment detection',
                 "không giải được CellGroupConfig: RRCReconfiguration sẽ không re-establish PDCP", f"{RRC_C}:2805"),
                (r'could not find UE context for CU UE ID', "CU-CP không còn UE context", f"{RRC_C}:2404")):
            bad = S.find(C, pattern, tr - TOL, tr + 0.5)
            if bad is not None:
                return r.block(f"CU-CP RRC: {text}", hit=bad, ref=ref)
        store = S.find(C, rf'UE {rx_hex(c.new_rnti)} storing CellGroupConfig .*\(len=(\d+)\)', tr - TOL, tr + 0.5)
        r.need("PROC", "CU-CP RRC: storing CellGroupConfig (store_cgc)", C, store)
        if store is not None:
            c.mark("t_cgc", store.t)
            r.details["cgc_len"] = int(store.g(1))

    @staticmethod
    def f1_ue_ctx_mod_resp_cgc(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._f1_ctx_resp(S, r, S.rt(36) or S.rt(35, "RECV"), "MODIFICATION", 7)

    # ---------------------------------------------------------------- Step 16: khác cell, F1 UE Context Setup ở DU mới
    @staticmethod
    def f1_ue_ctx_setup_request(S: ProcedureSession, r: MessageResult):
        """f1_ue_context_active=false (UE vừa sang DU mới) nên sau RRCReestablishmentComplete CU-CP gửi
        UEContextSetupRequest (proc 5) thay cho UEContextModificationRequest (query)."""
        c = S.ctx
        t0 = c.t("t_rrc") or S.rt(34)
        trig = S.find(C, r'Triggering UE Context Setup for UE (\d+) on DU (\d+)', t0 - TOL, t0 + 0.5)
        r.opt("PROC", "CU-CP RRC: Triggering UE Context Setup (f1_ue_context_active=false)", trig)
        cu = S.find(C, r'CU Task Received F1AP_UE_CONTEXT_SETUP_REQ', t0 - TOL, t0 + 0.5)
        r.need("SEND", "CU-CP F1AP: CU Task Received F1AP_UE_CONTEXT_SETUP_REQ", C, cu)
        ts = cu.t if cu else t0
        du = S.find_xer(D, ts - TOL, S.until_next(C, r'CU Task Received F1AP_UE_CONTEXT_SETUP_REQ', ts),
                        root="F1AP-PDU", proc=5, kind="initiatingMessage", direction="DEC",
                        pred=lambda x: x.ie_int(41) in (None, c.new_rnti))
        r.need("RECV", f"DU mới ({LOG_FILES[S.du_new]}): XER proc 5 UEContextSetupRequest", D, du)

    @staticmethod
    def du_setup_bearers(S: ProcedureSession, r: MessageResult):
        """DU mới thêm SRB2/DRB, tạo tunnel F1-U tới CU-UP, đặt cờ reestablishRLC trong CellGroupConfig."""
        c = S.ctx
        t0 = S.rt(38, "RECV")
        drb = S.find(D, r'Added drb (\d+) to UE (\d+)', t0 - TOL, t0 + 0.5)
        r.opt("PROC", "DU RLC: Added drb", drb)
        tun = S.find(D, r'Create tunnel TEID incoming (0x[0-9a-f]+) outgoing (0x[0-9a-f]+) to remote IPv4 ([\d.]+)',
                     t0 - TOL, t0 + 0.5)
        r.opt("PROC", "DU GTP-U: tạo tunnel F1-U tới CU-UP", tun)
        det = S.find(D, rf'UE {rx_rnti(c.new_rnti)}: Re-establishment detected, setting reestablishRLC flags', t0 - TOL, t0 + 0.5)
        r.need("PROC", "DU MAC: Re-establishment detected, setting reestablishRLC flags", D, det)
        bearers = S.find(D, rf'UE {rx_rnti(c.new_rnti)}: CellGroupConfig has (\d+) bearers', t0 - TOL, t0 + 0.5)
        if r.opt("PROC", "DU MAC: CellGroupConfig has N bearers", bearers):
            r.details["bearers"] = int(bearers.g(1))

    @staticmethod
    def f1_ue_ctx_setup_resp_cgc(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._f1_ctx_resp(S, r, S.rt(39) or S.rt(38, "RECV"), "SETUP", 5)

    # ---------------------------------------------------------------- E1 BearerContextModification (dùng chung)
    # Mỗi lần trao đổi là một cặp Request -> Response. Nhánh A có một lần (khi dựng RRCReconfiguration, rrc_gNB.c:1102);
    # nhánh B có thêm một lần ngay sau UEContextSetupResponse (rrc_gNB.c:2869). Lần k chỉ ghép với bằng chứng nằm sau
    # bằng chứng cùng loại của lần k-1, nên hai cặp không dùng chung một dòng log.
    @staticmethod
    def _e1_prev(S: ProcedureSession, key: str) -> float:
        return max((x[key] for x in S.ctx.e1x if x.get(key) is not None), default=-1.0)

    @staticmethod
    def _e1_request(S: ProcedureSession, r: MessageResult, t0: float, t1: Optional[float] = None):
        c = S.ctx
        prev = PacketParserFramework._e1_prev
        lo = lambda key, t: max(t, prev(S, key) + 1e-6)
        x: Dict[str, Optional[float]] = {}
        c.e1x.append(x)
        r.details["exchange"] = len(c.e1x)
        task = S.find(C, r'CUCP received E1AP_BEARER_CONTEXT_MODIFICATION_REQ', lo("task", t0 - TOL), t1 or t0 + 0.5)
        r.need("SEND", "CU-CP E1AP: CUCP received E1AP_BEARER_CONTEXT_MODIFICATION_REQ", C, task)
        ts = task.t if task else t0
        x["task"] = task.t if task else None
        send = S.find(C, r'e1apCUCP_send_BEARER_CONTEXT_MODIFICATION_REQUEST', lo("send", ts - TOL), ts + 0.5)
        x["send"] = send.t if send else None
        enc = S.find_xer(C, lo("enc", ts - TOL), (send.t if send else ts + 0.5) + TOL, root="E1AP-PDU", proc=9,
                         kind="initiatingMessage", direction="ENC")
        x["enc"] = enc.t if enc else None
        if enc is not None:
            r.need("SEND", "CU-CP E1AP: XER encode proc 9 BearerContextModificationRequest", C, enc)
            reest = enc.xer.flag_true("pDCP-Reestablishment")
            r.details["pDCP_Reestablishment"] = reest
            if not reest:
                r.warn("E1 Request không có pDCP-Reestablishment = true")
        else:
            r.need("SEND", "CU-CP E1AP: e1apCUCP_send_BEARER_CONTEXT_MODIFICATION_REQUEST", C, send)
        t_tx = send.t if send else ts
        pattern = r'UE (\d+): updating PDU session ID (\d+) \((\d+) setup, (\d+) modify bearers\)'
        up_id = enc.xer.ie_tag_int("GNB-CU-UP-UE-E1AP-ID") if enc else None
        pdu_id = enc.xer.ie_tag_int("pDU-Session-ID") if enc else None

        def matches(m, rec):
            return ((up_id is None or int(m[1]) == up_id)
                    and (pdu_id is None or int(m[2]) == pdu_id))

        rcv = S.find(P, pattern, lo("rcv", t_tx - TOL), t_tx + E1_WINDOW, pred=matches)
        # #45 chạy song song với RRC. Chỉ nhận bằng chứng muộn khi có đủ
        # định danh, trong cùng phiên và trước Request kế tiếp.
        if (not rcv and r.msg_def.msg_id == 45 and send and enc and up_id is not None
                and pdu_id is not None and c.cu_ue_id is not None
                and enc.xer.ie_tag_int("GNB-CU-CP-UE-E1AP-ID") == c.cu_ue_id):
            nxt = S.find(C, r'e1apCUCP_send_BEARER_CONTEXT_MODIFICATION_REQUEST', t_tx + 1e-6, S.t_end)
            end = nxt.t - TOL if nxt else S.t_end
            candidates = [h for h in S.find_all(P, pattern, t_tx + E1_WINDOW, end) if matches(h.m, h.rec)]
            if len(candidates) == 1:
                rcv = candidates[0]
                r.details["late_ms"] = round((rcv.t - t_tx) * 1000, 3)
                r.warn(f"CU-UP xử lý sau {r.details['late_ms']} ms, vượt cửa sổ ghép {E1_WINDOW:g} s của tool")
        x["rcv"] = rcv.t if rcv else None
        # SCTP_DATA_IND in ngay trước 'updating PDU session' của chính lần này
        r.opt("RECV", "CU-UP E1AP: CUUP received SCTP_DATA_IND",
              S.find(P, r'CUUP received SCTP_DATA_IND', lo("sctp", t_tx - TOL), rcv.t, last=True) if rcv else None)
        x["sctp"] = r.evidence[-1].rec.mono if rcv and r.evidence[-1].label.endswith("SCTP_DATA_IND") else None
        r.need("RECV", "CU-UP: e1_bearer_context_modif (updating PDU session, modify bearers)", P, rcv)
        if rcv is not None:
            c.cuup_ue_id = int(rcv.g(1))
            r.details.update(cuup_ue_id=int(rcv.g(1)), pdu_session=int(rcv.g(2)), modify=int(rcv.g(4)))

    @staticmethod
    def _cuup_drb(S: ProcedureSession, r: MessageResult, t0: float):
        c = S.ctx
        x = c.e1x[-1]
        lo = lambda key, t: max(t, PacketParserFramework._e1_prev(S, key) + 1e-6)
        bad = S.find(P, r'cannot re-establish DRB (\d+)', t0 - TOL, t0 + 0.5)
        if bad is not None:
            return r.block("CU-UP không có DRB để re-establish", hit=bad,
                           ref="openair2/LAYER2/nr_pdcp/nr_pdcp_oai_api.c:963")
        t_rcv = x.get("rcv") or t0
        t_lim = S.until_next(P, r'updating PDU session ID', t_rcv, 0.5)
        drbs = S.find_all(P, r'DRB (\d+) re-established', lo("drb", t0 - TOL), t_lim)
        r.need("SEND", "CU-UP PDCP: DRB n re-established", P, drbs[0] if drbs else None)
        x["drb"] = drbs[0].t if drbs else None
        # các DRB khác của cùng lần trao đổi: trước lần 'updating PDU session' kế tiếp (lần E1 sau)
        t_next = S.until_next(P, r'updating PDU session ID', drbs[0].t, 0.05) if drbs else 0.0
        same = [h for h in drbs if h.t < t_next]
        for extra in same[1:]:
            r.opt("SEND", "CU-UP PDCP: DRB re-established", extra)
        c.drbs_reest = [int(h.g(1)) for h in same]
        tun = S.find(P, r'UE ID (\d+): Update tunnel TEID incoming (0x[0-9a-f]+) outgoing (0x[0-9a-f]+) to remote IPv4 '
                        r'([\d.]+)', lo("tun", t0 - TOL), t_lim)
        x["tun"] = tun.t if tun else None
        r.need("RECV", "CU-UP GTP-U: Update tunnel F1-U tới DU", P, tun)
        if tun is not None:
            c.f1u_teid_in = int(tun.g(2), 16)
            r.details.update(drbs=c.drbs_reest, teid_in=tun.g(2), teid_out=tun.g(3), du_f1u=tun.g(4))

    @staticmethod
    def _e1_response(S: ProcedureSession, r: MessageResult, t0: float):
        c = S.ctx
        x = c.e1x[-1]
        lo = lambda key, t: max(t, PacketParserFramework._e1_prev(S, key) + 1e-6)
        task = S.find(P, r'CUUP received E1AP_BEARER_CONTEXT_MODIFICATION_RESP', lo("up_task", t0 - TOL), t0 + 0.5)
        x["up_task"] = task.t if task else None
        r.opt("SEND", "CU-UP E1AP: CUUP received E1AP_BEARER_CONTEXT_MODIFICATION_RESP", task)
        send = S.find(P, r'e1apCUUP_send_BEARER_CONTEXT_MODIFICATION_RESPONSE', lo("up_send", t0 - TOL), t0 + 0.5)
        x["up_send"] = send.t if send else None
        r.need("SEND", "CU-UP E1AP: e1apCUUP_send_BEARER_CONTEXT_MODIFICATION_RESPONSE", P, send)
        ts = send.t if send else t0
        # Không chặn ở lần gửi Response kế tiếp của CU-UP: hai Request liền nhau thì CU-UP gửi hai Response cách
        # nhau vài µs, trước khi CU-CP decode bản đầu (lab 20261204T094230Z-sc-crossfade). SCTP giữ thứ tự nên
        # bản decode đầu tiên sau lần trao đổi trước (lo) là của Response này.
        t1 = ts + 1.0
        dec = S.find_xer(C, lo("dec", ts - TOL), t1, root="E1AP-PDU", proc=9, kind="successfulOutcome", direction="DEC",
                         pred=lambda x: x.ie_int(2) in (None, c.cu_ue_id) and x.ie_int(3) in (None, c.cuup_ue_id))
        x["dec"] = dec.t if dec else None
        if dec is not None:
            r.need("RECV", "CU-CP E1AP: XER decode proc 9 BearerContextModificationResponse", C, dec)
            r.details["cucp_ue_e1ap_id"] = dec.xer.ie_int(2)
        else:
            r.need("RECV", "CU-CP: E1AP_BEARER_CONTEXT_MODIFICATION_RESP tới RRC (không có XER)", C,
                   S.find(C, r'RRC GNB Task Received E1AP_BEARER_CONTEXT_MODIFICATION_RESP', lo("dec", ts - TOL), t1))
        tr = dec.t if dec else ts
        rrc = S.find(C, rf'Received E1AP Bearer Context Modification Response for UE CU-CP ID {c.cu_ue_id}\b',
                     lo("rrc", tr - TOL), tr + 0.5)
        x["rrc"] = rrc.t if rrc else None
        r.need("PROC", "CU-CP RRC: Received E1AP Bearer Context Modification Response", C, rrc)
        # 'modified N bearers' in ngay sau dòng 'Received E1AP ...' của chính lần này
        mod = S.find(C, r'PDU session ID (\d+) modified (\d+) bearers, setup (\d+) bearers',
                     rrc.t, rrc.t + 0.5) if rrc else None
        if r.opt("PROC", "CU-CP RRC: modified N bearers", mod):
            r.details["modified"] = int(mod.g(2))

    @staticmethod
    def e1_mod_request_after_setup(S: ProcedureSession, r: MessageResult):
        t0 = S.rt(40, "RECV") or S.rt(40)
        PacketParserFramework._e1_request(S, r, t0, S.until_next(C, r'Generate RRCReconfiguration', t0, 0.5))

    @staticmethod
    def cuup_drb_after_setup(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._cuup_drb(S, r, S.rt(41, "RECV"))

    @staticmethod
    def e1_mod_response_after_setup(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._e1_response(S, r, S.rt(42) or S.rt(41, "RECV"))

    # ---------------------------------------------------------------- Step 13: RRCReconfiguration + SRB2 + E1
    @staticmethod
    def rrc_build_reconfiguration(S: ProcedureSession, r: MessageResult):
        t0 = S.ctx.t("t_cgc") or S.ctx.t("t_rrc")
        bad = S.find(C, r'Failed to generate RRCReconfiguration', t0 - TOL, t0 + 0.5)
        if bad is not None:
            return r.block("CU-CP không dựng được RRCReconfiguration sau re-establishment", hit=bad, ref=f"{RRC_C}:1082")
        fwd = S.find(C, r'Transparent forwarding CellGroupConfig \(len=(\d+) bytes\)', t0 - TOL, t0 + 0.5)
        r.need("SEND", "CU-CP RRC: Transparent forwarding CellGroupConfig", C, fwd)
        enc = S.find(C, r'RRCReconfiguration: Encoded \((\d+) bytes\)', t0 - TOL, t0 + 0.5)
        r.need("SEND", "CU-CP RRC: RRCReconfiguration Encoded", C, enc)
        ts = enc.t if enc else t0
        srb2 = S.find(C, r'SRB 2 re-established', ts - TOL, ts + 0.5)
        if srb2 is None:
            nf = S.find(C, r'cannot re-establish SRB 2', ts - TOL, ts + 0.5)
            if nf is not None:
                return r.block("PDCP không có SRB2", hit=nf, ref="openair2/LAYER2/nr_pdcp/nr_pdcp_oai_api.c:963")
        r.need("RECV", "CU-CP PDCP: SRB 2 re-established", C, srb2)
        if enc is not None:
            r.details["bytes"] = int(enc.g(1))

    @staticmethod
    def e1_bearer_ctx_mod_request(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._e1_request(S, r, S.rt(44) or S.ctx.t("t_cgc"))

    @staticmethod
    def cuup_drb_reestablish(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._cuup_drb(S, r, S.rt(45, "RECV"))

    @staticmethod
    def e1_bearer_ctx_mod_response(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._e1_response(S, r, S.rt(46) or S.rt(45, "RECV"))

    # ---------------------------------------------------------------- Step 14: RRCReconfiguration
    @staticmethod
    def f1_dl_rrc_reconfiguration(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(44) or S.ctx.t("t_cgc")
        gen = S.find(C, rf'\[DL\] \(cellID \w+, UE ID (\d+) RNTI {rx_hex(c.new_rnti)}\) Generate RRCReconfiguration after '
                        rf're-establishment \(bytes (\d+), xid (\d+)\)', t0 - TOL, t0 + 0.5)
        r.need("SEND", "CU-CP RRC: Generate RRCReconfiguration after re-establishment", C, gen)
        ts = gen.t if gen else t0
        send = S.find(C, r'CU send DL_RRC_MESSAGE_TRANSFER', ts - TOL, ts + 0.5)
        r.need("SEND", "CU-CP F1AP: CU send DL_RRC_MESSAGE_TRANSFER", C, send)
        ts = send.t if send else ts
        du = S.find_xer(D, ts - TOL, S.until_next(C, r'CU send DL_RRC_MESSAGE_TRANSFER', ts), root="F1AP-PDU", proc=12,
                        kind="initiatingMessage", direction="DEC",
                        pred=lambda x: x.ie_int(41) == c.new_rnti and x.ie_int(47) is None)
        r.need("RECV", "DU F1AP: XER proc 12 DLRRCMessageTransfer (RRCReconfiguration)", D, du)
        if gen is not None:
            c.xid_reconf = int(gen.g(3))
            r.details.update(bytes=int(gen.g(2)), xid=c.xid_reconf)

    @staticmethod
    def uu_rrc_reconfiguration(S: ProcedureSession, r: MessageResult):
        t0 = S.rt(48, "RECV")
        tx = S.find(D, r'RLC TX: sending sdu sn = (\d+) is_first = 1', t0 - TOL, t0 + 0.5)
        r.need("SEND", "DU RLC: RLC TX sending sdu (SRB1, RRCReconfiguration)" if tx is None or tx.rec.func != "generate_retx_pdu"
               else "DU RLC: RLC TX phát lại sdu (hết t-PollRetransmit)", D, tx)
        nothing = S.find(D, r'Received ACK for RRCReconfiguration, but nothing to apply', t0 - TOL, t0 + 2.0)
        if nothing is not None:
            r.warn("DU nhận ACK RRCReconfiguration nhưng không có gì để áp", nothing,
                   ref="openair2/LAYER2/NR_MAC_gNB/gNB_scheduler_dlsch.c:406")

    # ---------------------------------------------------------------- Step 15: RRCReconfigurationComplete
    @staticmethod
    def uu_reconfiguration_complete(S: ProcedureSession, r: MessageResult):
        # Có thể có MeasurementReport trước, sau hoặc cùng lúc với Complete.
        # Tìm ngược từ dòng decode của chính UE, rồi đối chiếu độ dài SDU.
        c = S.ctx
        t0 = S.rt(49, "SEND")
        complete = S.find(C, rf'UE ID {c.cu_ue_id} RNTI {rx_hex(c.new_rnti)}\) Received RRCReconfigurationComplete\b',
                          t0 - TOL, t0 + 4.0)
        decode = S.find(C, rf'UE {c.cu_ue_id}: Decoding DCCH 1 size (\d+)', t0 - TOL,
                        complete.t, last=True) if complete else None
        expected = int(decode.g(1)) + SRB_OVERHEAD if decode else None
        upper = min(t0 + 3.0, complete.t + TOL) if complete else t0 + 3.0
        hits = S.find_all(D, rf'Delivering SDU \(ue_id {c.new_rnti} is_srb 1 rb_id 1\) size (\d+)', t0 - TOL, upper)
        if expected is not None:
            hits = [h for h in hits if int(h.g(1)) == expected]
        label = "DU RLC: Delivering SDU SRB1 (RRCReconfigurationComplete)"
        if expected is not None:
            label += f", size {expected}"
        if len(hits) > 1:
            label += " (nhiều SDU phù hợp, chưa xác định được gói)"
        du = r.need("RECV", label, D, hits[0] if len(hits) == 1 else None)
        if du:
            r.details["sdu_size"] = int(du.g(1))
            if complete and not decode:
                r.warn("Thiếu độ dài DCCH để đối chiếu SDU SRB1")

    @staticmethod
    def f1_ul_rrc_reconf_complete(S: ProcedureSession, r: MessageResult):
        PacketParserFramework._f1_ul_rrc(S, r, S.rt(50, "RECV"), "RRCReconfigurationComplete")

    @staticmethod
    def rrc_reconfiguration_complete(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(51, "RECV")
        # Dùng lại chính PDU đã ghép ở #51. Một SDU khác có thể chỉ cách vài µs.
        ind = next((Hit(e.rec) for e in S.r(51).ev("RECV") if "calling pdcp_data_ind" in e.rec.msg), None)
        r.need("SEND", "CU-CP F1AP -> PDCP: pdcp_data_ind SRB1", C, ind)
        ts = ind.t if ind else t0
        for pattern, text, ref in ((r'Received RRC Reconfiguration Complete with xid (\d+) while no transaction is ongoing',
                                    "không có transaction nào đang chờ", f"{RRC_C}:2337"),
                                   (r'Received unexpected transaction type (\d+) for xid (\d+)',
                                    "loại transaction không đúng", f"{RRC_C}:2344")):
            bad = S.find(C, pattern, ts - TOL, ts + 0.5)
            if bad is not None:
                return r.block(f"CU-CP RRC: {text}", hit=bad, ref=ref)
        rrc = S.find(C, rf'\[UL\] \(cellID \w+, UE ID {c.cu_ue_id} RNTI {rx_hex(c.new_rnti)}\) Received RRCReconfigurationComplete',
                     ts - TOL, ts + 0.5)
        r.need("RECV", "CU-CP RRC: Received RRCReconfigurationComplete (t_cfg)", C, rrc)
        # Một dòng PDCP có thể xen giữa dòng Decoding và thẻ <UL-DCCH-Message>.
        end = rrc.t if rrc else ts + 0.5
        decode = S.find(C, rf'\bUE {c.cu_ue_id}: Decoding DCCH 1 size \d+', ts - TOL, end, last=True)
        xer = S.find_xer(C, decode.t if decode else ts - TOL, end, root="UL-DCCH-Message",
                         rrc_msg="rrcReconfigurationComplete", last=True)
        r.opt("PROC", "XER UL-DCCH rrcReconfigurationComplete", xer)
        ongoing = S.find(C, r'transaction (\d+) still ongoing for action (\d+)', ts - TOL, ts + 0.5)
        if ongoing is not None:
            r.warn("còn transaction RRC khác đang chờ", ongoing, ref=f"{RRC_C}:2351")
        if xer is not None and xer.xer.xid is not None:
            r.details["xid"] = xer.xer.xid
            if c.xid_reconf is not None and xer.xer.xid != c.xid_reconf:
                return r.block(f"xid Complete ({xer.xer.xid}) khác RRCReconfiguration ({c.xid_reconf})")
        elif rrc:
            r.warn("Thiếu XID trong XER UL-DCCH, chưa đối chiếu được giao dịch RRC")
        if rrc is not None:
            c.mark("t_cfg", rrc.t)

    # ---------------------------------------------------------------- Step 16: báo DU, DU re-establish RLC
    @staticmethod
    def f1_ue_ctx_mod_complete_indicator(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = c.t("t_cfg") or S.rt(52)
        cu = S.find(C, r'CU Task Received F1AP_UE_CONTEXT_MODIFICATION_REQ', t0 - TOL, t0 + 0.5)
        r.need("SEND", "CU-CP F1AP: UEContextModificationRequest", C, cu)
        ts = cu.t if cu else t0
        du = S.find_xer(D, ts - TOL, S.until_next(C, r'CU Task Received F1AP_UE_CONTEXT_MODIFICATION_REQ', ts),
                        root="F1AP-PDU", proc=7, kind="initiatingMessage", direction="DEC",
                        pred=lambda x: x.ie_int(41) == c.new_rnti and x.has("RRCReconfigurationCompleteIndicator"))
        r.need("RECV", "DU F1AP: XER proc 7 có RRCReconfigurationCompleteIndicator", D, du)

    @staticmethod
    def du_rlc_reestablish(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(53, "RECV")
        conf = S.find(D, r'DU received confirmation of successful RRC Reconfiguration', t0 - TOL, t0 + 0.5)
        r.need("SEND", "DU MAC: DU received confirmation of successful RRC Reconfiguration", D, conf)
        still = S.find(D, r'reconfigCellGroup still present, did we miss ACK for RRCReconfiguration', t0 - TOL, t0 + 0.5)
        if still is not None:
            r.warn("DU còn reconfigCellGroup (thiếu ACK RRCReconfiguration?)", still, ref=f"{MAC_DL}:936")
        lcids = S.find_all(D, rf'UE {rx_rnti(c.new_rnti)}: Re-establishing RLC for LCID (\d+)', t0 - TOL, t0 + 0.5)
        r.need("RECV", "DU RLC: Re-establishing RLC for LCID n", D, lcids[0] if lcids else None)
        for extra in lcids[1:]:
            r.opt("RECV", "DU RLC: Re-establishing RLC for LCID", extra)
        c.lcid_reest = [int(h.g(1)) for h in lcids]
        r.details["lcids"] = c.lcid_reest

    @staticmethod
    def f1_ue_ctx_mod_resp_final(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(54) or S.rt(53, "RECV")
        du = S.find(D, r'DU Task Received F1AP_UE_CONTEXT_MODIFICATION_RESP', t0 - TOL, t0 + 0.5)
        r.need("SEND", "DU F1AP: DU Task Received F1AP_UE_CONTEXT_MODIFICATION_RESP", D, du)
        ts = du.t if du else t0
        t1 = S.until_next(D, r'DU Task Received F1AP_UE_CONTEXT_MODIFICATION_RESP', ts, 1.0)
        cu = S.find_xer(C, ts - TOL, t1, root="F1AP-PDU", proc=7, kind="successfulOutcome", direction="DEC",
                        pred=lambda x: x.ie_int(41) == c.new_rnti)
        if cu is not None:
            r.need("RECV", "CU-CP F1AP: XER proc 7 UEContextModificationResponse", C, cu)
        else:
            r.need("RECV", "CU-CP: F1AP_UE_CONTEXT_MODIFICATION_RESP tới RRC (không có XER)", C,
                   S.find(C, r'RRC GNB Task Received F1AP_UE_CONTEXT_MODIFICATION_RESP', ts - TOL, t1))

    # ---------------------------------------------------------------- Step 17: user plane
    @staticmethod
    def du_drb_ul_sdu(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = c.t("t_cfg")
        sdu = S.find(D, rf'Delivering SDU \(ue_id {c.new_rnti} is_srb 0 rb_id (\d+)\) size (\d+)', t0 - TOL, t0 + 10.0,
                     pred=lambda m, rec: int(m[1]) in c.drbs_reest)
        r.need("RECV", "DU RLC: Delivering SDU DRB (gói UL đầu tiên sau re-establishment)", D, sdu)
        if sdu is not None:
            r.details.update(drb=int(sdu.g(1)), size=int(sdu.g(2)))

    @staticmethod
    def f1u_ul_data(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(56)
        if c.f1u_teid_in is None:
            return r.block("không biết TEID F1-U phía CU-UP (bước E1 chưa cho ra 'Update tunnel TEID incoming')")
        teid = f"0x{c.f1u_teid_in:x}"
        # DU: "sending a packet to UE:RAB:TEID <RNTI hex>/<bearer>/<TEID phía CU-UP>"
        drb = S.r(56).details["drb"]
        du = S.find(D, rf'sending a packet to UE:RAB:TEID {rx_hex(c.new_rnti)}/{drb}/{teid}\b', t0 - TOL, t0 + 0.5)
        if du is None and not S.az.has_pattern(S.real(D), r'\[GTPU\]\s+D '):
            r.details["no_gtpu_debug"] = True
            r.missing.append(("SEND", f"DU GTP-U: sending a packet to TEID {teid} (không thấy log debug GTP-U ở DU)", D))
        else:
            r.need("SEND", f"DU GTP-U: gửi G-PDU tới TEID {teid}", D, du)
        ts = du.t if du else t0
        size = S.r(56).details["size"]
        cu = S.find(P, rf'Received a ({size}) bytes packet for: TEID:{teid}\b', ts - TOL, ts + 1.0)
        r.need("RECV", f"CU-UP GTP-U: nhận G-PDU TEID {teid}", P, cu)
        if cu is not None:
            c.mark("t_drb_rx", cu.t)
            r.details["bytes"] = int(cu.g(1))

    @staticmethod
    def cuup_pdcp_deliver(S: ProcedureSession, r: MessageResult):
        c = S.ctx
        t0 = S.rt(57, "RECV")
        drb = S.r(56).details["drb"]
        dlv = S.find(P, rf'deliver_sdu_drb\(\) \(drb ({drb})\) sending message to SDAP size (\d+)', t0, t0 + 1.0)
        r.need("PROC", "CU-UP PDCP: deliver_sdu_drb -> SDAP (t_drb)", P, dlv)
        if dlv is None:
            return
        c.mark("t_drb", dlv.t)
        reord = S.find(P, rf'check_t_reordering: entity \(DRB\) ({drb})\b', t0 - TOL, dlv.t + TOL)
        if reord is not None:
            r.opt("PROC", "CU-UP PDCP: t-Reordering hết hạn trước khi giao", reord)
            r.details["reordering_wait_ms"] = round((dlv.t - t0) * 1000, 3)
        r.details["drb"] = int(dlv.g(1))


# ==================================================================================================
# 7. CALL FLOW (thứ tự theo mã OAI 2026.w47)
# ==================================================================================================

PP = PacketParserFramework
E = Entity
GTP = "openair3/ocp-gtpu/gtp_itf.cpp"
PDCP_API = "openair2/LAYER2/nr_pdcp/nr_pdcp_oai_api.c"
F1_CU_RRC = "openair2/F1AP/f1ap_cu_rrc_message_transfer.c"
F1_DU_RRC = "openair2/F1AP/f1ap_du_rrc_message_transfer.c"

# kind: inter (giữa hai node gNB: cần log cả hai phía), uu_ul / uu_dl (Uu: chỉ phía DU, xác nhận bằng bản tin phản
# hồi), ngap_out / ngap_in (NGAP: chỉ phía CU-CP), intra, self.  iface: giao diện + lớp thủ tục theo ASN.1
# (C1 = class 1 có Response/Complete, C2 = class 2 không có), dùng cho kiểm tra cặp đi -> về (REPLIES).
M = MessageDefinition
# Nhánh lỗi / cảnh báo của code gNB theo bản tin (docs/ban-tin-va-nhanh-log-gnb.pdf). Sau handler, tool tìm các dòng này
# trong cửa sổ của bản tin (từ bằng chứng cuối của bản tin trước tới bằng chứng cuối của bản tin này + ERR_AFTER; bản
# tin còn thiếu bằng chứng: + ERR_MISSING; không có bằng chứng nào: + ERR_WAIT), và chỉ nhận dòng in đúng từ lệnh LOG ở file:dòng ghi kèm (cùng một câu lỗi có
# thể in ở nhiều hàm, ví dụ "could not find UE context ..." ở rrc_gNB_decode_dcch và rrc_CU_process_ue_context_*):
#   STOP: gNB dừng thủ tục ở nhánh này -> bản tin BLOCKED, chỉ ra dòng lỗi (kể cả khi handler thấy dòng khác)
#   WARN: gNB cảnh báo rồi đi tiếp -> bản tin WARN
# {new}/{old}: RNTI mới/cũ (mẫu hex, số 0 đầu tùy chọn: rx_rnti); {new_dec}/{old_dec}: cùng giá trị ở dạng thập phân (UE ID của RLC/MAC).
ERR_AFTER = 0.05   # dòng lỗi in trong cùng lần xử lý, ngay sau bằng chứng cuối
ERR_WAIT = 0.5
# bản tin thiếu bằng chứng: dòng lỗi có thể đến sau cả chuỗi thử lại của gNB (lab 20261203T172335Z: 3 lần NACK Msg4,
# "RA Procedure failed at Msg4" sau Generate Msg4 đầu 116 ms) -> tìm tới hết khoảng chờ của handler (Msg4: 2 s)
ERR_MISSING = 2.0
RA_SCHED = "openair2/LAYER2/NR_MAC_gNB/gNB_scheduler_primitives.c"
MAC_UL = "openair2/LAYER2/NR_MAC_gNB/gNB_scheduler_uci.c"
RLC_API = "openair2/LAYER2/nr_rlc/nr_rlc_oai_api.c"
F1_DU_IUL = "openair2/F1AP/f1ap_du_rrc_message_transfer.c"
F1_CU_IUL = "openair2/F1AP/f1ap_cu_rrc_message_transfer.c"
F1_CU_UE = "openair2/F1AP/f1ap_cu_ue_context_management.c"
DU_UL_RRC = (D, r'Failed to encode F1 UL RRC MESSAGE TRANSFER', "DU không mã hóa được F1 ULRRCMessageTransfer",
             f"{F1_DU_IUL}:85")
CU_UL_RRC = [
    (C, r'Received F1 on stream != 0', "CU-CP nhận F1 UL RRC trên stream SCTP khác 0", f"{F1_CU_IUL}:73"),
    (C, r'cannot decode F1 UL RRC message Transfer', "CU-CP không giải mã được F1 ULRRCMessageTransfer",
     f"{F1_CU_IUL}:82"),
    (C, r'unknown CU UE ID \d+', "CU-CP không biết CU UE ID", f"{F1_CU_IUL}:88"),
    (C, r'unexpected DU UE ID \d+ received, expected it to be \d+', "DU UE ID không khớp (DU chưa cập nhật ID?)",
     f"{F1_CU_IUL}:98"),
    (C, r'Unexpected UL RRC MESSAGE for SRB \d+', "UL RRC trên SRB < 1", f"{F1_CU_IUL}:104"),
]
DCCH_ERR = [
    (C, r'could not find UE context for CU UE ID \d+, aborting transaction', "CU-CP RRC không còn UE context",
     f"{RRC_C}:2404"),
    (C, r'Received message on SRB \d+, discarding message', "bản tin UL-DCCH trên SRB không hợp lệ", f"{RRC_C}:2410"),
    (C, r'Failed to decode UL-DCCH', "CU-CP RRC không giải mã được UL-DCCH", f"{RRC_C}:2421"),
]
MSG4_FAIL = (D, r'UE {new}: RA Procedure failed at Msg4', "DU: hết số lần phát lại Msg4, RA hỏng", f"{RA_C}:2238")
SRB1_NO_RB = (D, r'Fatal, no RB found for ue {new_dec}\b', "DU RLC không tìm thấy bearer của gói SRB1", f"{RLC_API}:439")
E1_RESP_STOP = (C, r'no UE with CU-CP UE ID \d+ found', "CU-CP không còn UE của E1 Response", f"{RRC_C}:3608")
E1_RESP_WARN = [
    (C, r'UE \d+: PDU session ID \d+ not found', "CU-CP không thấy PDU session trong E1 Response", f"{RRC_C}:3633"),
    (C, r'E1: DRB \d+ not found for PDU session \d+', "CU-CP không thấy DRB của PDU session", f"{RRC_C}:3659"),
]
E1_REQ_WARN = (C, r'Failed to append E1 DRB mod for reestablishment', "không thêm được DRB vào E1 Request",
               f"{RRC_C}:1212")
CUUP_TUN = (P, r'Update tunnel for a existing ue id \d+, but wrong bearer_id', "CU-UP: tunnel F1-U sai bearer_id",
            "openair3/ocp-gtpu/gtp_itf.cpp:662")
# lệnh LOG nằm trong macro RETURN_IF_INVALID_ASSOC_ID (rrc_gNB_du.h:42): dòng log mang hàm và số dòng nơi gọi macro
DU_OFFLINE = lambda line: (C, r'cannot send data: invalid assoc_id 0, DU offline',
                           "DU offline (assoc_id 0): CU-CP không gửi được", f"{RRC_C}:{line}")
MODREQ_ENC = (C, r'Failed to encode F1 UE Context Modification Request',
              "CU-CP không mã hóa được UEContextModificationRequest", f"{F1_CU_UE}:130")
MODRESP_DEC = (C, r'cannot decode F1 UE Context Modification Response',
               "CU-CP không giải mã được UEContextModificationResponse", f"{F1_CU_UE}:144")
DL_RRC_ENC = (C, r'Failed to encode F1 DL RRC MESSAGE TRANSFER', "CU-CP không mã hóa được F1 DLRRCMessageTransfer",
              f"{F1_CU_IUL}:47")
RELC_DEC = (C, r'cannot decode F1 UE Context Release Complete', "CU-CP không giải mã được UEContextReleaseComplete",
            f"{F1_CU_UE}:111")
DU_NO_UE = (D, r'could not find UE with RNTI {new}\b', "DU không thấy UE", f"{MAC_DL}:882")

GNB_ERRORS: Dict[int, List[Tuple[str, Any, str, str, str]]] = {
    3: [("STOP", D, r'TC-RNTI {new}: exceeded RA window, cannot schedule Msg2', "DU quá cửa sổ RAR, không gửi Msg2",
         f"{RA_C}:1682")],
    5: [("STOP", D, r'nr_process_mac_pdu\(\) Invalid CCCH1 message', "DU MAC: CCCH1 không hợp lệ, bỏ gói",
         "openair2/LAYER2/NR_MAC_gNB/gNB_scheduler_ulsch.c:498"),
        ("STOP", D, r'SRB0 already exists for UE {new}', "DU RLC: SRB0 đã có, không chuyển CCCH", f"{RLC_API}:1065"),
        ("STOP", D, r'prepare_initial_ul_rrc_message\(\) returned false, cannot forward CCCH message',
         "DU MAC: không chuyển được CCCH lên CU-CP", "openair2/LAYER2/NR_MAC_gNB/gNB_scheduler_ulsch.c:515"),
        ("WARN", D, r'Maximum number of UE alllowed at DU reached\. Cannot serve UE {new}',
         "DU đã đủ số UE tối đa (vẫn chuyển CCCH lên CU-CP)", f"{RA_SCHED}:4162")],
    6: [("STOP", D, r'Failed to encode F1 INITIAL UL RRC MESSAGE TRANSFER',
         "DU không mã hóa được F1 InitialULRRCMessageTransfer", f"{F1_DU_IUL}:64"),
        ("STOP", C, r'cannot decode F1 initial UL RRC message Transfer',
         "CU-CP không giải mã được F1 InitialULRRCMessageTransfer", f"{F1_CU_IUL}:25")],
    9: [("STOP", C, r'In NGAP_UE_CONTEXT_RELEASE_REQ: invalid UE', "RRC: UE context rỗng, không gửi NGAP release",
         f"{RRC_NGAP}:1353")],
    10: [("STOP", C, r'In NGAP_UE_CONTEXT_RELEASE_COMMAND: unknown UE from gNB_ue_ngap_id',
          "RRC không biết UE trong lệnh release của AMF", f"{RRC_NGAP}:1643")],
    11: [("STOP", C, r'Failed to encode F1 context release command',
          "CU-CP không mã hóa được UEContextReleaseCommand", f"{F1_CU_UE}:97"),
         ("WARN", DO, r'UE Context Release Command for unknown RNTI {old}', "DU không còn UE này (đã tự xóa?)",
          f"{MAC_DL}:1109")],
    12: [("STOP",) + RELC_DEC],
    13: [("WARN", C, r'Trying to free a NULL UE context', "RRC: UE context đã rỗng khi xóa",
          "openair2/RRC/NR/rrc_gNB_UE_context.c:143")],
    16: [("STOP",) + DL_RRC_ENC,
         ("STOP", C, r'Send RRCReject to RNTI {new}', "không có DU→CU container: CU-CP gửi RRCReject (UE bị từ chối)",
          "openair2/RRC/NR/rrc_gNB.c:692")],
    17: [("STOP",) + MSG4_FAIL],
    18: [("STOP",) + SRB1_NO_RB],
    19: [("STOP",) + DU_UL_RRC] + [("STOP",) + x for x in CU_UL_RRC],
    20: [("STOP",) + x for x in DCCH_ERR],
    21: [("WARN", DO, r'UE Context Release Command for unknown RNTI {old}', "DU cũ không còn UE này (đã tự xóa?)",
          f"{MAC_DL}:1109")],
    22: [("STOP",) + RELC_DEC],
    25: [("STOP",) + DL_RRC_ENC,
         ("STOP", D, r'Current and old gNB DU UE ID are the same \({new}\), cannot do reestablishment',
          "DU: ID cũ = ID mới, không làm re-establishment", f"{MAC_DL}:1263")],
    30: [("STOP",) + MSG4_FAIL],
    32: [("STOP",) + SRB1_NO_RB],
    33: [("STOP",) + DU_UL_RRC] + [("STOP",) + x for x in CU_UL_RRC],
    34: [("STOP", C, r'expected presence of rrcReestablishmentComplete',
          "UL-DCCH không có rrcReestablishmentComplete", f"{RRC_C}:2045")] + [("STOP",) + x for x in DCCH_ERR],
    35: [("STOP",) + DU_OFFLINE(1320), ("STOP",) + MODREQ_ENC],
    36: [("STOP",) + DU_NO_UE],
    37: [("STOP",) + MODRESP_DEC],
    38: [("STOP", C, r'UE \d+: no PCell for reestablishment on different DU', "khác DU mà CU-CP không có PCell",
          f"{RRC_C}:1330"),
         ("STOP", C, r'Failed to encode F1 UE CONTEXT SETUP REQUEST',
          "CU-CP không mã hóa được UEContextSetupRequest", f"{F1_CU_UE}:32")],
    40: [("STOP", C, r'cannot decode F1 UE Context Setup Resp', "CU-CP không giải mã được UEContextSetupResponse",
          f"{F1_CU_UE}:52")],
    41: [("WARN",) + E1_REQ_WARN],
    42: [("STOP",) + CUUP_TUN],
    43: [("STOP",) + E1_RESP_STOP] + [("WARN",) + x for x in E1_RESP_WARN],
    45: [("WARN",) + E1_REQ_WARN],
    46: [("STOP",) + CUUP_TUN],
    47: [("STOP",) + E1_RESP_STOP] + [("WARN",) + x for x in E1_RESP_WARN],
    48: [("STOP", C, r'\) Generate RRCReconfiguration \(bytes',
          "CU-CP gửi RRCReconfiguration thường (CellGroupConfig không có cờ re-establishment)", f"{RRC_C}:1105")],
    50: [("STOP",) + SRB1_NO_RB],
    51: [("STOP",) + DU_UL_RRC] + [("STOP",) + x for x in CU_UL_RRC],
    52: [("STOP", C, r'Received RRC Reconfiguration Complete with xid \d+ while no transaction is ongoing',
          "không có transaction nào chờ xid này", f"{RRC_C}:2337"),
         ("STOP", C, r'Received unexpected transaction type \d+ for xid \d+', "loại transaction không đúng",
          f"{RRC_C}:2344"),
         ("WARN", C, r'transaction \d+ still ongoing for action \d+', "còn transaction khác đang chờ", f"{RRC_C}:2351")],
    53: [("STOP",) + DU_OFFLINE(2364), ("STOP",) + MODREQ_ENC],
    54: [("STOP", D, r'RRC reconfiguration outcome unsuccessful', "CU-CP báo cấu hình hỏng", f"{MAC_DL}:927"),
         ("STOP",) + DU_NO_UE],
    55: [("STOP",) + MODRESP_DEC],
    58: [("STOP", P, r'fatal, no RB found for UE ID/RNTI', "CU-UP PDCP không thấy DRB", f"{PDCP_API}:423")],
}


def check_gnb_errors(S: "ProcedureSession", res: MessageResult):
    """Áp GNB_ERRORS cho một bản tin sau khi handler chạy (xem chú thích bảng)."""
    entries = GNB_ERRORS.get(res.msg_def.msg_id)
    if not entries or res.status == FlowStatus.SKIPPED:
        return
    if res.status == FlowStatus.BLOCKED and any(e.label == "nhánh lỗi" for e in res.evidence):
        return
    c = S.ctx
    ids = {"new": rx_rnti(c.new_rnti), "old": rx_rnti(c.old_rnti), "new_dec": str(c.new_rnti), "old_dec": str(c.old_rnti)}
    prev = None
    for r in reversed(S.results[:-1]):
        monos = [e.rec.mono for e in r.evidence if e.rec.mono is not None]
        if monos:
            prev = max(monos)
            break
    mine = [e.rec.mono for e in res.evidence if e.rec.mono is not None]
    lo = prev if prev is not None else S.t_ref
    if mine:
        lo = min(lo, min(mine))
    hi = (max(mine) if mine else lo) + (ERR_MISSING if res.missing else ERR_AFTER if mine else ERR_WAIT)
    for kind, src, pattern, text, ref in entries:
        line = int(ref.rsplit(":", 1)[1])
        hit = S.find(src, pattern.format(**ids), lo - TOL, hi,
                     pred=lambda m, rec, line=line: rec.code_line is None or rec.code_line == line)
        if hit is None:
            continue
        if kind == "STOP":
            res.missing = []
            return res.block(f"gNB: {text}", hit=hit, ref=ref)
        if not any(e.rec is hit.rec for e in res.evidence):
            res.warn(text, hit=hit, ref=ref)


CALL_FLOW_MESSAGES: List[MessageDefinition] = [
    # Bước 1-5: chung cho mọi trường hợp
    M(1, "DU detects UL failure of old UE", E.MAC, E.MAC, "self", "common",
      "MAC đếm PUSCH DTX của UE cũ, quá ngưỡng thì báo UL failure và ngừng lập lịch UE (không bắt buộc)", PP.du_ul_failure,
      [f"{ULSCH_C}:1063 _nr_rx_sdu_crc()", "openair2/LAYER2/NR_MAC_gNB/gNB_scheduler_primitives.c:4260 "
       "nr_mac_check_ul_failure()"], ["không có UL failure trước t_req -> SKIPPED"], iface="DU"),
    M(2, "Msg1 PRACH preamble", E.UE, E.MAC, "uu_ul", "common",
      "DU nhận preamble, cấp TC-RNTI (= RNTI mới)", PP.msg1_prach,
      [f"{RA_C}:766 nr_initiate_ra_proc()"],
      ["không có Request sau UL failure -> NO_REESTABLISHMENT"], iface="Uu"),
    M(3, "Msg2 Random Access Response", E.MAC, E.UE, "uu_dl", "common",
      "DU gửi RAR; UE nhận được thì mới gửi Msg3 (#4)", PP.msg2_rar,
      [f"{RA_C}:1661 nr_generate_Msg2()"], iface="Uu"),
    M(4, "Msg3 RRCReestablishmentRequest", E.UE, E.MAC, "uu_ul", "common",
      "UL-CCCH RRCReestablishmentRequest trên PUSCH Msg3", PP.msg3_reest_request,
      [f"{ULSCH_C} nr_rx_ra_sdu()"], ["RA failed at state WAIT_Msg3 (msg3 max harq) -> BLOCKED"], iface="Uu"),
    M(5, "UL-CCCH SDU -> RLC SRB0", E.MAC, E.RLC, "intra", "common",
      "MAC tách SDU CCCH khỏi Msg3, tạo UE mới ở RLC với SRB0 và SRB1", PP.ccch_sdu_to_rlc,
      [f"{ULSCH_C}:415 nr_process_mac_pdu()", "openair2/LAYER2/nr_rlc/nr_rlc_oai_api.c nr_rlc_activate_srb0()"]),
    M(6, "F1AP InitialULRRCMessageTransfer", E.F1_DU, E.F1_CU, "inter", "common",
      "F1AP proc 11 (class 2): C-RNTI mới, DU UE ID, RRCContainer, DUtoCURRCContainer", PP.f1_initial_ul_rrc,
      [f"{F1_DU_RRC}:47 DU_send_INITIAL_UL_RRC_MESSAGE_TRANSFER()",
       f"{F1_CU_RRC}:20 CU_handle_INITIAL_UL_RRC_MESSAGE_TRANSFER()"], iface="F1AP-C2"),
    M(7, "RRC decodes UL-CCCH", E.F1_CU, E.RRC, "intra", "common",
      "F1AP chuyển bản tin cho RRC qua ITTI, RRC giải UL-CCCH ra RRCReestablishmentRequest", PP.rrc_decode_ccch,
      [f"{RRC_C}:2533 rrc_gNB_process_initial_ul_rrc_message()"]),
    M(8, "Validate RRCReestablishmentRequest", E.RRC, E.RRC, "self", "common",
      "RRC kiểm PCI, C-RNTI cũ, DU và cell, UE context, AS security, shortMAC-I, SRB2/DRB rồi chọn: re-establish, fallback hay bỏ yêu cầu (t_req)",
      PP.rrc_validate_request, [f"{RRC_C}:1529 rrc_handle_RRCReestablishmentRequest()"],
      ["DROP: PCI/C-RNTI ngoài dải, không thấy DU/cell (return, UE chờ T301)",
       "FALLBACK: không MTC, không context, chưa AS security, shortMAC-I sai, không SRB2/DRB, AMF đã release, "
       "PCI khác cùng DU", "A: cùng DU; B: khác DU (release DU cũ); C: rollback HO"]),
    # Bước 6-7: fallback RRCSetup
    M(9, "NGAP UEContextReleaseRequest", E.NGAP, E.NGAP, "ngap_out", "fallback",
      "fallback: CU-CP xin AMF release UE cũ (class 2, AMF trả lời bằng UEContextReleaseCommand)",
      PP.ngap_release_request,
      [f"{RRC_C}:1762 fallback_rrc_setup", f"{RRC_NGAP}:1347 rrc_gNB_send_NGAP_UE_CONTEXT_RELEASE_REQ()"],
      ["không còn context / AMF đã release -> SKIPPED"], iface="NGAP-C2"),
    M(10, "NGAP UEContextReleaseCommand", E.NGAP, E.RRC, "ngap_in", "fallback",
      "AMF ra lệnh release UE cũ", PP.ngap_release_command,
      [f"{RRC_NGAP}:1635 rrc_gNB_process_NGAP_UE_CONTEXT_RELEASE_COMMAND()"], iface="NGAP-C1"),
    M(11, "F1AP UEContextReleaseCommand (old UE)", E.F1_CU, E.F1_DU, "inter", "fallback",
      "CU-CP xóa UE cũ ở DU", PP.f1_release_old_ue,
      [f"{RRC_NGAP}:1680 rrc_gNB_process_NGAP_UE_CONTEXT_RELEASE_COMMAND()", f"{MAC_DL}:1100 ue_context_release_command()"],
      iface="F1AP-C1"),
    M(12, "F1AP UEContextReleaseComplete (old UE)", E.F1_DU, E.F1_CU, "inter", "fallback",
      "DU xác nhận đã xóa UE cũ", PP.f1_release_complete_old_ue,
      [f"{RRC_C}:3260 rrc_CU_process_ue_context_release_complete()"], iface="F1AP-C1"),
    M(13, "NGAP UEContextReleaseComplete", E.RRC, E.NGAP, "ngap_out", "fallback",
      "CU-CP báo AMF đã release xong UE cũ", PP.ngap_release_complete,
      [f"{RRC_NGAP}:1692 rrc_gNB_send_NGAP_UE_CONTEXT_RELEASE_COMPLETE()"], iface="NGAP-C1"),
    M(14, "E1AP BearerContextReleaseCommand", E.RRC, E.E1_UP, "inter", "fallback",
      "CU-CP xóa bearer của UE cũ ở CU-UP", PP.e1_release_command,
      [f"{RRC_NGAP}:1666 rrc_gNB_process_NGAP_UE_CONTEXT_RELEASE_COMMAND()",
       "openair2/E1AP/e1ap.c:489 e1apCUUP_handle_BEARER_CONTEXT_RELEASE_COMMAND()"], iface="E1AP-C1"),
    M(15, "E1AP BearerContextReleaseComplete", E.E1_UP, E.RRC, "inter", "fallback",
      "CU-UP xác nhận đã xóa bearer", PP.e1_release_complete,
      ["openair2/E1AP/e1ap.c:483 e1apCUUP_send_BEARER_CONTEXT_RELEASE_COMPLETE()",
       "openair2/E1AP/e1ap.c:502 e1apCUCP_handle_BEARER_CONTEXT_RELEASE_COMPLETE()"], iface="E1AP-C1"),
    M(16, "F1AP DLRRCMessageTransfer (RRCSetup)", E.F1_CU, E.F1_DU, "inter", "fallback",
      "fallback: tạo UE context mới, RRCSetup trên SRB0", PP.f1_dl_rrc_setup,
      [f"{RRC_C}:654 rrc_gNB_generate_RRCSetup()"], iface="F1AP-C2"),
    M(17, "Msg4 RRCSetup", E.MAC, E.UE, "uu_dl", "fallback",
      "DU gửi Msg4 mang RRCSetup, UE ACK HARQ", PP.msg4_rrc_setup,
      [f"{RA_C}:1920 nr_generate_Msg4_MsgB()", f"{RA_C}:2219 nr_check_Msg4_MsgB_Ack()"], iface="Uu"),
    M(18, "RRCSetupComplete", E.UE, E.RLC, "uu_ul", "fallback",
      "UL-DCCH trên SRB1, phản hồi của RRCSetup", PP.uu_rrc_setup_complete,
      ["openair2/LAYER2/nr_rlc/nr_rlc_oai_api.c:443 deliver_sdu()"], iface="Uu"),
    M(19, "F1AP ULRRCMessageTransfer (RRCSetupComplete)", E.F1_DU, E.F1_CU, "inter", "fallback",
      "F1AP proc 13 SRB1", PP.f1_ul_rrc_setup_complete,
      [f"{F1_CU_RRC}:70 CU_handle_UL_RRC_MESSAGE_TRANSFER()"], iface="F1AP-C2"),
    M(20, "PDCP -> RRC: RRCSetupComplete", E.PDCP_C, E.RRC, "intra", "fallback",
      "PDCP giải mã SRB1, RRC nhận RRCSetupComplete: UE kết nối lại từ đầu với context mới", PP.rrc_setup_complete,
      [f"{RRC_C}:2448 rrc_gNB_decode_dcch()"]),
    # Bước 8: khác cell (khác DU), release UE ở DU cũ
    M(21, "F1AP UEContextReleaseCommand (old DU)", E.F1_CU, E.F1_DU, "inter", "other",
      "CU-CP release UE cũ ở DU cũ ngay khi nhận request ở DU mới", PP.f1_release_old_du,
      [f"{RRC_C}:1697 rrc_handle_RRCReestablishmentRequest()", f"{MAC_DL}:1100 ue_context_release_command()"],
      iface="F1AP-C1"),
    M(22, "F1AP UEContextReleaseComplete (old DU)", E.F1_DU, E.F1_CU, "inter", "other",
      "DU cũ xác nhận đã xóa UE", PP.f1_release_complete_old_du,
      [f"{MAC_DL}:1100 ue_context_release_command()", f"{RRC_C}:3260 rrc_CU_process_ue_context_release_complete()"],
      iface="F1AP-C1"),
    # Bước 9-10: re-establishment (cùng cell và khác cell)
    M(23, "Generate RRCReestablishment", E.RRC, E.RRC, "self", "reest",
      "RRC dẫn xuất K_gNB* theo PCI và ARFCN của cell mới, mã hóa DL-DCCH RRCReestablishment (ghi xid)", PP.rrc_generate_reestablishment,
      [f"{RRC_C}:1233 rrc_gNB_generate_RRCReestablishment()", "openair2/RRC/NR/MESSAGES/asn1_msg.c do_RRCReestablishment()"]),
    M(24, "PDCP re-establish SRB1 + security", E.RRC, E.PDCP_C, "intra", "reest",
      "Đặt khóa nea/nia mới cho PDCP, re-establish SRB1, đẩy RRCReestablishment xuống PDCP", PP.pdcp_srb1_reestablish,
      [f"{PDCP_API}:946 nr_pdcp_reestablishment()"]),
    M(25, "F1AP DLRRCMessageTransfer (RRCReestablishment)", E.F1_CU, E.F1_DU, "inter", "reest",
      "F1AP proc 12 (class 2) có oldgNB-DU-UE-F1AP-ID = C-RNTI cũ", PP.f1_dl_rrc_reestablishment,
      [f"{F1_CU_RRC}:42 CU_send_DL_RRC_MESSAGE_TRANSFER()", f"{F1_DU_RRC}:28 DU_handle_DL_RRC_MESSAGE_TRANSFER()"],
      ["thiếu IE 47 -> DU không gộp context"], iface="F1AP-C2"),
    # Bước 11: cùng cell, DU gộp UE cũ
    M(26, "DU MAC takes over old UE context", E.F1_DU, E.MAC, "intra", "same",
      "process_reestablishment: MAC xóa UE theo RNTI cũ, chuyển cấu hình của nó sang RNTI mới", PP.du_mac_reestablishment,
      [f"{MAC_DL}:1233 dl_rrc_message_transfer()", f"{MAC_DL}:1136 process_reestablishment()"],
      ["couldn't find UE -> BLOCKED", "old UE no F1 connection -> WARN", "other reest pending -> WARN"]),
    M(27, "RLC context old ID -> new ID", E.MAC, E.RLC, "intra", "same",
      "RLC đổi UE ID cũ sang ID mới, re-establish SRB1", PP.rlc_update_ue_id,
      ["openair2/LAYER2/nr_rlc/nr_rlc_oai_api.c:1092 nr_rlc_update_id()"]),
    M(28, "F1-U tunnels old ID -> new ID", E.F1_DU, E.F1_DU, "self", "same",
      "GTP-U gắn các tunnel F1-U của UE cũ sang UE ID mới", PP.gtpu_update_ue_id, [f"{GTP}:891 gtpv1u_update_ue_id()"]),
    # Bước 12: khác cell, DU mới
    M(29, "DU mới: không có UE cũ để gộp", E.F1_DU, E.MAC, "intra", "other",
      "DLRRCMessageTransfer mang oldgNB-DU-UE-F1AP-ID của DU cũ; DU mới không có UE đó nên chỉ ghi log, giữ RLC tạo từ Msg3",
      PP.du_new_without_old_ue, [f"{MAC_DL}:1233 dl_rrc_message_transfer()", f"{MAC_DL}:1136 process_reestablishment()"],
      ["couldn't find UE -> BLOCKED"]),
    # Bước 13-14: re-establishment
    M(30, "Msg4 RRCReestablishment", E.MAC, E.UE, "uu_dl", "reest",
      "Contention resolution + DL-DCCH RRCReestablishment trên SRB1; UE ACK HARQ", PP.msg4_rrc_reestablishment,
      [f"{RA_C}:1920 nr_generate_Msg4_MsgB()", f"{RA_C}:2219 nr_check_Msg4_MsgB_Ack()"], iface="Uu"),
    M(31, "RA with C-RNTI MAC CE (UL grant)", E.UE, E.MAC, "uu_ul", "reest",
      "Không bắt buộc: UE chạy RA để có grant UL, DU nhận MAC CE C-RNTI và cấp grant", PP.ra_crnti_mac_ce,
      [f"{ULSCH_C}:363 lcid_crnti_lookahead()", f"{ULSCH_C}:939 nr_rx_ra_sdu_rx()"], iface="Uu"),
    M(32, "RRCReestablishmentComplete", E.UE, E.RLC, "uu_ul", "reest",
      "UL-DCCH trên SRB1, phản hồi của RRCReestablishment", PP.uu_reestablishment_complete,
      ["openair2/LAYER2/nr_rlc/nr_rlc_oai_api.c:443 deliver_sdu()"], iface="Uu"),
    M(33, "F1AP ULRRCMessageTransfer (ReestComplete)", E.F1_DU, E.F1_CU, "inter", "reest",
      "F1AP proc 13 (class 2) SRB1", PP.f1_ul_rrc_reest_complete,
      [f"{F1_DU_RRC}:75 DU_send_UL_NR_RRC_MESSAGE_TRANSFER()", f"{F1_CU_RRC}:70 CU_handle_UL_RRC_MESSAGE_TRANSFER()"],
      ["unknown CU UE ID / unexpected DU UE ID -> BLOCKED"], iface="F1AP-C2"),
    M(34, "PDCP -> RRC: RRCReestablishmentComplete", E.PDCP_C, E.RRC, "intra", "reest",
      "PDCP giải mã SRB1, RRC nhận RRCReestablishmentComplete (t_rrc); xid phải khớp RRCReestablishment", PP.rrc_reestablishment_complete,
      [f"{RRC_C}:2399 rrc_gNB_decode_dcch()", f"{RRC_C}:1313 rrc_gNB_process_RRCReestablishmentComplete()"]),
    # Bước 15: cùng cell, F1 UE Context Modification
    M(35, "F1AP UEContextModificationRequest (query)", E.F1_CU, E.F1_DU, "inter", "same",
      "F1AP proc 7 GNB-DUConfigurationQuery: xin CellGroupConfig mới", PP.f1_ue_ctx_mod_query,
      [f"{RRC_C}:1313 rrc_gNB_process_RRCReestablishmentComplete()", f"{MAC_DL}:853 ue_context_modification_request()"],
      iface="F1AP-C1"),
    M(36, "DU builds CellGroupConfig (reestablishRLC)", E.F1_DU, E.MAC, "intra", "same",
      "MAC dựng CellGroupConfig mới, đặt cờ reestablishRLC cho SRB2 và DRB", PP.du_build_cellgroup,
      [f"{MAC_DL}:690 update_cellgroup_for_reestablishment()"],
      ["only one LCID -> BLOCKED (không có Response)", "double reestablishment race -> WARN"]),
    M(37, "F1AP UEContextModificationResponse (CellGroupConfig)", E.F1_DU, E.F1_CU, "inter", "same",
      "F1AP proc 7 successfulOutcome có DUtoCURRCInformation.cellGroupConfig", PP.f1_ue_ctx_mod_resp_cgc,
      [f"{RRC_C}:3035 rrc_CU_process_ue_context_modification_response()", f"{RRC_C}:1377 store_cgc()"],
      ["empty CGC / decode CGC failed / no UE context -> BLOCKED"], iface="F1AP-C1"),
    # Bước 16: khác cell, F1 UE Context Setup ở DU mới + E1 lần 1
    M(38, "F1AP UEContextSetupRequest (DU mới)", E.F1_CU, E.F1_DU, "inter", "other",
      "F1AP proc 5: f1_ue_context_active=false nên CU-CP dựng SRB2/DRB ở DU mới bằng UE Context Setup",
      PP.f1_ue_ctx_setup_request,
      [f"{RRC_C}:1315 rrc_gNB_process_RRCReestablishmentComplete()", f"{RRC_C}:4331 rrc_f1_ue_context_setup_for_target_du()",
       f"{MAC_DL}:719 ue_context_setup_request()"], iface="F1AP-C1"),
    M(39, "DU mới dựng bearer + CellGroupConfig (reestablishRLC)", E.F1_DU, E.MAC, "intra", "other",
      "DU mới thêm SRB2, DRB, tạo tunnel F1-U tới CU-UP, đặt cờ reestablishRLC trong CellGroupConfig", PP.du_setup_bearers,
      [f"{MAC_DL}:719 ue_context_setup_request()", f"{MAC_DL}:690 update_cellgroup_for_reestablishment()"]),
    M(40, "F1AP UEContextSetupResponse (CellGroupConfig)", E.F1_DU, E.F1_CU, "inter", "other",
      "F1AP proc 5 successfulOutcome có CellGroupConfig", PP.f1_ue_ctx_setup_resp_cgc,
      [f"{RRC_C}:2828 rrc_CU_process_ue_context_setup_response()", f"{RRC_C}:1377 store_cgc()"],
      ["empty CGC / decode CGC failed / no UE context -> BLOCKED"], iface="F1AP-C1"),
    M(41, "E1AP BearerContextModificationRequest (sau UE Ctx Setup)", E.RRC, E.E1_UP, "inter", "other",
      "Báo CU-UP tunnel F1-U của DU mới, pDCP-Reestablishment (lần 1)", PP.e1_mod_request_after_setup,
      [f"{RRC_C}:2869 rrc_CU_process_ue_context_setup_response()", f"{RRC_C}:1187 cuup_notify_reestablishment()"],
      iface="E1AP-C1"),
    M(42, "CU-UP re-establishes DRB + F1-U tunnel (sau UE Ctx Setup)", E.E1_UP, E.PDCP_U, "intra", "other",
      "Lần 1: PDCP re-establish DRB, chuyển tunnel F1-U sang địa chỉ và TEID của DU mới", PP.cuup_drb_after_setup,
      [f"{PDCP_API}:946 nr_pdcp_reestablishment()", f"{GTP}:649 GtpuUpdateTunnelOutgoingAddressAndTeid()"]),
    M(43, "E1AP BearerContextModificationResponse (sau UE Ctx Setup)", E.E1_UP, E.RRC, "inter", "other",
      "Lần 1: E1AP proc 9 successfulOutcome", PP.e1_mod_response_after_setup,
      ["openair2/E1AP/e1ap.c:362", f"{RRC_C}:3602 rrc_gNB_process_e1_bearer_context_modif_resp()"], iface="E1AP-C1"),
    # Bước 17-21: re-establishment
    M(44, "Build RRCReconfiguration + PDCP re-establish SRB2", E.RRC, E.PDCP_C, "intra", "reest",
      "RRC dựng RRCReconfiguration kèm CellGroupConfig vừa nhận (is_reestablishment), PDCP re-establish SRB2", PP.rrc_build_reconfiguration,
      [f"{RRC_C}:1067 rrc_gNB_generate_dedicatedRRCReconfiguration()"]),
    M(45, "E1AP BearerContextModificationRequest", E.RRC, E.E1_UP, "inter", "reest",
      "E1AP proc 9, pDCP-Reestablishment = true cho mỗi DRB", PP.e1_bearer_ctx_mod_request,
      [f"{RRC_C}:1102 rrc_gNB_generate_dedicatedRRCReconfiguration()", f"{RRC_C}:1187 cuup_notify_reestablishment()",
       "openair2/LAYER2/nr_pdcp/cucp_cuup_handler.c:372 e1_bearer_context_modif()"], iface="E1AP-C1"),
    M(46, "CU-UP re-establishes DRB PDCP + F1-U tunnel", E.E1_UP, E.PDCP_U, "intra", "reest",
      "PDCP re-establish DRB (pDCP-Reestablishment), cập nhật tunnel F1-U tới DU", PP.cuup_drb_reestablish,
      [f"{PDCP_API}:946 nr_pdcp_reestablishment()", f"{GTP}:649 GtpuUpdateTunnelOutgoingAddressAndTeid()"]),
    M(47, "E1AP BearerContextModificationResponse", E.E1_UP, E.RRC, "inter", "reest",
      "E1AP proc 9 successfulOutcome", PP.e1_bearer_ctx_mod_response,
      ["openair2/E1AP/e1ap.c:362", f"{RRC_C}:3602 rrc_gNB_process_e1_bearer_context_modif_resp()"], iface="E1AP-C1"),
    M(48, "F1AP DLRRCMessageTransfer (RRCReconfiguration)", E.F1_CU, E.F1_DU, "inter", "reest",
      "F1AP proc 12 (class 2) mang RRCReconfiguration (xid)", PP.f1_dl_rrc_reconfiguration,
      [f"{RRC_C}:1105 rrc_gNB_generate_dedicatedRRCReconfiguration()"], iface="F1AP-C2"),
    M(49, "RRCReconfiguration", E.RLC, E.UE, "uu_dl", "reest",
      "DU phát RRCReconfiguration trên SRB1; UE nhận được thì gửi Complete (#50)", PP.uu_rrc_reconfiguration,
      ["openair2/LAYER2/nr_rlc/nr_rlc_entity_am.c"], ["ACK nhưng không có gì để áp -> WARN"], iface="Uu"),
    M(50, "RRCReconfigurationComplete", E.UE, E.RLC, "uu_ul", "reest",
      "UL-DCCH trên SRB1, phản hồi của RRCReconfiguration", PP.uu_reconfiguration_complete,
      ["openair2/LAYER2/nr_rlc/nr_rlc_oai_api.c:443 deliver_sdu()"], iface="Uu"),
    M(51, "F1AP ULRRCMessageTransfer (ReconfigComplete)", E.F1_DU, E.F1_CU, "inter", "reest",
      "F1AP proc 13 (class 2) SRB1", PP.f1_ul_rrc_reconf_complete,
      [f"{F1_CU_RRC}:70 CU_handle_UL_RRC_MESSAGE_TRANSFER()"], iface="F1AP-C2"),
    M(52, "PDCP -> RRC: RRCReconfigurationComplete", E.PDCP_C, E.RRC, "intra", "reest",
      "PDCP giải mã SRB1, RRC nhận RRCReconfigurationComplete (t_cfg); xid khớp, transaction REESTABLISH_COMPLETE", PP.rrc_reconfiguration_complete,
      [f"{RRC_C}:2294 handle_rrcReconfigurationComplete()"],
      ["no transaction / unexpected type -> BLOCKED", "transaction still ongoing -> WARN"]),
    M(53, "F1AP UEContextModificationRequest (CompleteIndicator)", E.F1_CU, E.F1_DU, "inter", "reest",
      "F1AP proc 7 RRCReconfigurationCompleteIndicator", PP.f1_ue_ctx_mod_complete_indicator,
      [f"{RRC_C}:2294 handle_rrcReconfigurationComplete()"], iface="F1AP-C1"),
    M(54, "DU re-establishes RLC (SRB2, DRB)", E.F1_DU, E.RLC, "intra", "reest",
      "DU nhận xác nhận cấu hình xong, re-establish RLC cho các LCID có cờ reestablishRLC (SRB2, DRB)", PP.du_rlc_reestablish,
      [f"{MAC_DL}:853 ue_context_modification_request()",
       "openair2/LAYER2/nr_rlc/nr_rlc_oai_api.c:618 nr_rlc_reestablish_entity()"],
      ["reconfigCellGroup still present -> WARN"]),
    M(55, "F1AP UEContextModificationResponse", E.F1_DU, E.F1_CU, "inter", "reest",
      "F1AP proc 7 successfulOutcome", PP.f1_ue_ctx_mod_resp_final,
      [f"{RRC_C}:3035 rrc_CU_process_ue_context_modification_response()"], iface="F1AP-C1"),
    M(56, "DRB UL SDU at DU RLC", E.UE, E.RLC, "uu_ul", "reest",
      "Gói UL DRB đầu tiên sau RRCReconfigurationComplete", PP.du_drb_ul_sdu,
      ["openair2/LAYER2/nr_rlc/nr_rlc_oai_api.c:443 deliver_sdu()"], iface="Uu"),
    M(57, "F1-U UL G-PDU", E.F1_DU, E.PDCP_U, "inter", "reest",
      "GTP-U trên tunnel F1-U mới (TEID từ bước E1)", PP.f1u_ul_data,
      [f"{GTP}:1358 Gtpv1uHandleGpdu()"], iface="F1-U"),
    M(58, "CU-UP PDCP delivers DRB SDU (t_drb)", E.PDCP_U, E.PDCP_U, "self", "reest",
      "PDCP của CU-UP giao SDU đầu tiên của DRB cho SDAP để ra N3 (t_drb)", PP.cuup_pdcp_deliver,
      [f"{PDCP_API}:401 deliver_sdu_drb()"]),
]

CALL_FLOW_BY_ID = {m.msg_id: m for m in CALL_FLOW_MESSAGES}
assert [m.msg_id for m in CALL_FLOW_MESSAGES] == list(range(1, len(CALL_FLOW_MESSAGES) + 1))

# Cặp đi -> về. Thủ tục class 1 (F1AP UEContextSetup/Modification/Release, E1AP BearerContextModification/Release,
# NGAP UEContextRelease) có Response/Complete trong CÙNG bước. Bản tin xuống UE chỉ có log phía DU nên được xác nhận
# bằng bản tin UE gửi lên sau đó (cùng bước hoặc bước sau). Class 2 (F1AP Initial/DL/UL RRC Message Transfer, NGAP
# UEContextReleaseRequest) không có Response theo ASN.1; ReleaseRequest được AMF trả lời bằng ReleaseCommand.
REPLIES: List[Tuple[int, int, str]] = [
    (2, 3, "Msg1 -> Msg2 (RAR)"),
    (3, 4, "RAR -> Msg3: DU nhận Msg3 nghĩa là UE đã nhận RAR"),
    (4, 30, "Msg3 -> Msg4 (contention resolution, chờ CU-CP tạo RRCReestablishment)"),
    (4, 17, "Msg3 -> Msg4 (contention resolution, fallback mang RRCSetup)"),
    (9, 10, "NGAP UEContextReleaseRequest (class 2) -> AMF trả UEContextReleaseCommand"),
    (10, 13, "NGAP UEContextRelease: Command -> Complete"),
    (11, 12, "F1AP UEContextRelease: Command -> Complete (UE cũ)"),
    (14, 15, "E1AP BearerContextRelease: Command -> Complete"),
    (17, 18, "RRCSetup -> RRCSetupComplete"),
    (21, 22, "F1AP UEContextRelease: Command -> Complete (DU cũ, khác cell)"),
    (30, 32, "RRCReestablishment -> RRCReestablishmentComplete"),
    (31, 32, "Msg3 C-RNTI -> grant UL: DU nhận Complete trên grant đó"),
    (35, 37, "F1AP UEContextModification (query): Request -> Response"),
    (38, 40, "F1AP UEContextSetup (DU mới): Request -> Response"),
    (41, 43, "E1AP BearerContextModification lần 1 (khác cell): Request -> Response"),
    (45, 47, "E1AP BearerContextModification: Request -> Response"),
    (49, 50, "RRCReconfiguration -> RRCReconfigurationComplete"),
    (53, 55, "F1AP UEContextModification (CompleteIndicator): Request -> Response"),
]
REPLY_OF: Dict[int, List[int]] = {}
for _req, _resp, _ in REPLIES:
    REPLY_OF.setdefault(_req, []).append(_resp)

# Bản tin có điều kiện: bỏ qua thì không làm bước thất bại.
OPTIONAL_MSGS = {1, 31}


# Trường hợp (case) của bước nghiệp vụ, theo path của bản tin: "" chung, "fallback", "same" (cùng cell: UE quay lại
# DU đang giữ context, nhánh A; nhánh C quay về cell nguồn sau HO hỏng cũng đi đường này), "other" (khác cell, khác
# DU: nhánh B), "reest" (cùng cell và khác cell, không có ở fallback). Phiên thuộc trường hợp nào thì bước của trường
# hợp khác là SKIPPED.
CASE_TEXT = {"fallback": "Fallback", "same": "Cùng cell", "other": "Khác cell", "reest": "Re-establishment"}


def create_business_steps() -> List[BusinessStep]:
    B = BusinessStep
    return [
        B(1, "DU loses old UE (UL failure)", "PUSCH DTX ở DU cũ", [1], "DU 'Detected UL Failure'"),
        B(2, "Random access: Msg1, Msg2", "PRACH -> RAR", [2, 3], "DU 'initiating RA ... TC-RNTI'"),
        B(3, "Msg3 RRCReestablishmentRequest", "Msg3, CCCH", [4, 5], "DU 'PUSCH TC_RNTI'"),
        B(4, "F1 Initial UL RRC transfer", "F1AP proc 11", [6, 7], "CU XER proc 11"),
        B(5, "CU-CP validates request", "chọn trường hợp: fallback / cùng cell / khác cell / drop", [8],
          "CU 'Reestablishment RNTI ... req C-RNTI' (t_req)"),
        B(6, "Fallback: AMF releases old UE", "NGAP 42 -> 41, F1/E1 release", list(range(9, 16)),
          "CU XER NGAP proc 41", case="fallback"),
        B(7, "Fallback: RRCSetup -> Complete", "RRCSetup, RRCSetupComplete", list(range(16, 21)),
          "CU 'Received RRCSetupComplete'", case="fallback"),
        B(8, "Khác cell: release UE at old DU", "F1AP UEContextRelease với DU cũ", [21, 22],
          "DU cũ XER proc 6", case="other"),
        B(9, "RRCReestablishment + PDCP SRB1", "K_gNB*, SRB1", [23, 24], "CU 'Send RRCReestablishment'", case="reest"),
        B(10, "F1 DL RRC (RRCReestablishment)", "proc 12 có oldgNB-DU-UE-F1AP-ID", [25], "DU XER proc 12 IE 47",
          case="reest"),
        B(11, "Cùng cell: DU takes over old UE", "MAC, RLC, F1-U đổi sang RNTI mới", [26, 27, 28],
          "DU 'Update old UE ID'", case="same"),
        B(12, "Khác cell: new DU has no old UE", "process_reestablishment chỉ ghi log", [29],
          "DU 'no matching UE-associated F1-connection'", case="other"),
        B(13, "Msg4 RRCReestablishment", "contention resolution, HARQ ACK", [30], "DU 'Received Ack of Msg4'",
          case="reest"),
        B(14, "RRCReestablishmentComplete", "Uu -> F1 UL -> RRC", [31, 32, 33, 34], "CU 'Received ...Complete' (t_rrc)",
          case="reest"),
        B(15, "Cùng cell: F1 UE Ctx Mod (CellGroupConfig)", "query -> response", [35, 36, 37],
          "CU 'storing CellGroupConfig'", case="same"),
        B(16, "Khác cell: F1 UE Ctx Setup + E1 lần 1", "UE Context Setup ở DU mới, E1 báo tunnel F1-U",
          [38, 39, 40, 41, 42, 43], "CU 'storing CellGroupConfig'", case="other"),
        B(17, "PDCP SRB2 + E1 DRB re-establish", "SRB2, E1 proc 9", [44, 45, 46, 47], "CU 'modified N bearers'",
          case="reest"),
        B(18, "RRCReconfiguration", "F1 DL + Uu", [48, 49], "DU 'RLC TX' SRB1", case="reest"),
        B(19, "RRCReconfigurationComplete", "Uu + F1 UL -> RRC", [50, 51, 52], "CU 'Received ...Complete' (t_cfg)",
          case="reest"),
        B(20, "F1 UE Ctx Mod: complete indicator", "DU re-establish RLC", [53, 54, 55], "DU 'Re-establishing RLC'",
          case="reest"),
        B(21, "User plane resumes", "F1-U -> CU-UP PDCP", [56, 57, 58], "CU-UP 'deliver_sdu_drb' (t_drb)",
          case="reest"),
    ]


# ==================================================================================================
# 8. ANALYZER
# ==================================================================================================

RE_ANCHOR = r'Reestablishment RNTI (\w+) req C-RNTI (\w+) physCellId (\d+) cause (.+)$'
RE_RA_CRNTI_DONE = r'RA with C-RNTI (\w+) complete'


class ReestablishmentFlowAnalyzer:
    def __init__(self, paths: Dict[Source, Optional[str]]):
        self.paths = paths
        self.records: Dict[Source, List[LogRecord]] = {}
        self.raw: Dict[Source, List[str]] = {}
        self._sorted: Dict[Source, Tuple[List[LogRecord], List[float]]] = {}
        self.last_mono: Dict[Source, float] = {}
        self.sessions: List[ProcedureSession] = []
        self.self_recoveries = 0
        self.notes: List[str] = []

    def load_logs(self):
        for src, path in self.paths.items():
            if not path:
                continue
            recs, raw = parse_log_file(path, src)
            self.records[src], self.raw[src] = recs, raw
            timed = [r for r in recs if r.mono is not None]
            if timed:
                self.last_mono[src] = max(r.mono for r in timed)
        for src in DU_SOURCES + (Source.CUCP,):
            recs = self.records.get(src, [])
            active = any("Task Received F1AP_" in r.msg for r in recs) if src in DU_SOURCES else True
            if recs and active and not self.has_asn1_debug(src):
                self.notes.append(f"{LOG_FILES[src]}: không thấy khối 'ASN1 ... PRINT START', "
                                  "không thể kiểm tra đầy đủ các IE của F1AP/E1AP")
            if recs and not any(r.func for r in recs[:200]):
                self.notes.append(f"{LOG_FILES[src]}: không có '(hàm:dòng)' (thiếu global_log_options line_num,function)")

    def sorted_records(self, src: Source) -> Tuple[List[LogRecord], List[float]]:
        if src not in self._sorted:
            recs = sorted((r for r in self.records.get(src, []) if r.mono is not None), key=lambda r: (r.mono, r.line))
            self._sorted[src] = (recs, [r.mono for r in recs])
        return self._sorted[src]

    def has_asn1_debug(self, src: Source) -> bool:
        return any(r.xer_kind in ("DEC", "ENC") for r in self.records.get(src, []))

    def has_pattern(self, src: Source, pattern: str) -> bool:
        rx = R(pattern)
        return any(rx.search(r.raw) for r in self.records.get(src, []))

    def ul_failure_bursts(self) -> List[Hit]:
        """Đợt UL failure ở DU: dòng 'Detected UL Failure' đầu tiên của một RNTI; các dòng sau cùng RNTI thuộc cùng
        đợt cho tới khi cờ được xóa (RA C-RNTI xong: nr_mac_reset_ul_failure, gNB_scheduler_ulsch.c:921) hoặc UE bị
        xóa ('Remove NR rnti')."""
        out: List[Hit] = []
        rx = R(RX_UL_FAIL)
        for src in DU_SOURCES:
            recs = self.sorted_records(src)[0]
            open_: Dict[int, Hit] = {}
            for rec in recs:
                m = rx.search(rec.msg)
                if m:
                    rnti = int(m.group(1), 16)
                    if rnti not in open_:
                        open_[rnti] = Hit(rec, m)
                        out.append(open_[rnti])
                    continue
                if not open_:
                    continue
                m = R(RE_RA_CRNTI_DONE).search(rec.msg) or R(r'Remove NR rnti 0x(\w+)').search(rec.msg)
                if m:
                    open_.pop(int(m.group(1), 16), None)
        return sorted(out, key=lambda h: h.t)

    def discover_sessions(self):
        """Phiên = một RRCReestablishmentRequest ở CU-CP (anchor), kèm đợt UL failure của C-RNTI cũ nếu có. Đợt UL
        failure không có request nào sau đó tạo phiên riêng (UE không re-establish), trừ khi DU thấy UE quay lại
        bằng RA C-RNTI (UE tự hồi, không phải re-establishment)."""
        rx_a = R(RE_ANCHOR)
        anchors = [Hit(r, m) for r in self.sorted_records(Source.CUCP)[0] for m in [rx_a.search(r.msg)] if m]
        bursts = self.ul_failure_bursts()
        recovered = {}
        for src in DU_SOURCES:
            for rec in self.sorted_records(src)[0]:
                m = R(RE_RA_CRNTI_DONE).search(rec.msg)
                if m:
                    recovered.setdefault((src, int(m.group(1), 16)), []).append(rec.mono)
        used = set()
        items: List[Tuple[float, Optional[Hit], Optional[Hit]]] = []
        for a in anchors:
            old = int(a.g(2), 16)
            cand = [u for u in bursts if id(u) not in used and int(u.g(1), 16) == old
                    and a.t - UL_FAIL_LOOKBACK <= u.t <= a.t + TOL
                    and not any(u.t < t < a.t for t in recovered.get((u.rec.source, old), []))]
            uf = cand[-1] if cand else None
            if uf is not None:
                used.add(id(uf))
            items.append((a.t, a, uf))
        for u in bursts:
            if id(u) in used:
                continue
            rnti = int(u.g(1), 16)
            nxt_req = min((a.t for a in anchors if int(a.g(2), 16) == rnti and a.t > u.t), default=float("inf"))
            if any(u.t < t < nxt_req for t in recovered.get((u.rec.source, rnti), [])):
                self.self_recoveries += 1
                continue        # UE quay lại bằng RA C-RNTI: tự hồi, không phải re-establishment
            items.append((u.t, None, u))
        items.sort(key=lambda x: x[0])
        anchor_times = [a.t for a in anchors]
        for n, (t, a, u) in enumerate(items, 1):
            later_a = [x for x in anchor_times if x > t + TOL]
            t_end = later_a[0] - TOL if later_a else float("inf")
            self.sessions.append(ProcedureSession(self, n, a, u, t_end))

    def run_analysis(self) -> bool:
        self.load_logs()
        self.discover_sessions()
        for s in self.sessions:
            evaluate_session(s)
        return True

    def statistics_summary(self) -> str:
        parts = [f"{LOG_FILES[s]}={len(self.records[s])}" for s in Source if s in self.records]
        return "Records: " + ", ".join(parts)


def confirm_rrc_without_du_xer(S: ProcedureSession, res: MessageResult) -> bool:
    """Chỉ đọc các mốc CU-CP trực tiếp khi DU không in XER. Không suy ra IE 47, ACK hay DRB."""
    c = S.ctx
    if (c.cu_ue_id is None or "du_sctp_line" not in res.details or len(res.missing) != 1
            or S.az.has_asn1_debug(S.du_new)):
        return False
    # S.find cắt tại Request tiếp theo. Giới hạn thêm theo lần gửi tới chính UE này.
    ident = rf'UE ID {c.cu_ue_id} RNTI {rx_hex(c.new_rnti)}\)'
    start = max(e.rec.mono for e in res.ev("SEND"))
    rrc = S.find(C, rf'\[UL\] \(cellID (\w+), {ident} Received RRCReestablishmentComplete\b', start)
    if not rrc:
        return False
    cell = rf'\(cellID {rrc.g(1)}, {ident}'
    gen = S.find(C, rf'\[DL\] {cell} Generate RRCReconfiguration after re-establishment '
                    rf'\(bytes \d+, xid (\d+)\)', rrc.t)
    if not gen:
        return False
    cfg = S.find(C, rf'\[UL\] {cell} Received RRCReconfigurationComplete\b', gen.t)
    if not cfg or S.find(C, rf'\[DL\] {cell} Generate RRCReconfiguration \(bytes', rrc.t, cfg.t):
        return False
    # OAI ghi Received trước khi chạy handle_rrcReconfigurationComplete và kiểm transaction.
    if any(S.find(C, pattern, gen.t, cfg.t + 0.5) for kind, _, pattern, _, _ in GNB_ERRORS[52] if kind == "STOP"):
        return False
    for lo, hi, name, xid in ((start, rrc.t, "rrcReestablishmentComplete", c.xid_reest),
                              (gen.t, cfg.t, "rrcReconfigurationComplete", int(gen.g(1)))):
        xer = S.find_xer(C, lo, hi, root="UL-DCCH-Message", rrc_msg=name, last=True)
        if xer and xer.xer.xid is not None and xid is not None and xer.xer.xid != xid:
            return False
    c.mark("t_rrc", rrc.t)
    c.mark("t_cfg", cfg.t)
    S.context_notes.extend([("CU-CP nhận RRCReestablishmentComplete", rrc),
                            ("CU-CP tạo RRCReconfiguration sau re-establishment", gen),
                            ("CU-CP nhận RRCReconfigurationComplete", cfg)])
    return True


def evaluate_session(S: ProcedureSession):
    halted: Optional[MessageResult] = None
    e1_blocked = False
    S.pick_dus()
    for md in CALL_FLOW_MESSAGES:
        res = MessageResult(md)
        S.results.append(res)
        S.by_id[md.msg_id] = res
        case = session_case(S)
        why = case_skip_reason(S, md.path, case) if case and (halted is None or halted.msg_def.msg_id > 8) else None
        if why:
            res.skip(why)
            continue
        if md.msg_id == 48 and halted and 45 <= halted.msg_def.msg_id <= 47 and halted.outcome != Outcome.ANALYSIS_ERROR:
            # OAI gửi RRCReconfiguration song song với xử lý E1.
            e1_blocked = True
            halted = None
        if md.msg_id >= 56 and (e1_blocked or "late_ms" in S.r(45).details):
            res.reason = "E1 thiếu hoặc đến muộn, không thể ghép chắc chắn gói DRB qua thời gian gián đoạn"
            continue
        if halted is not None:
            res.reason = f"dừng sau #{halted.msg_def.msg_id}"
            continue
        try:
            md.handler(S, res)
            check_gnb_errors(S, res)
            if res.status == FlowStatus.NOT_ANALYZED and res.missing:
                if md.msg_id == 25 and confirm_rrc_without_du_xer(S, res):
                    res.outcome = Outcome.RRC_CONFIRMED
                if md.msg_id == 57 and res.details.get("no_gtpu_debug") and res.ev("RECV"):
                    # DU RLC (#56) và CU-UP có đúng TEID + số byte. Vẫn kiểm PDCP (#58)
                    # từ mốc CU-UP nhận, không điền thay bằng chứng gửi còn thiếu.
                    res.outcome = Outcome.RRC_CONFIRMED
        except Exception as exc:  # lỗi tool không được che thành kết luận nghiệp vụ
            res.block(f"lỗi tool khi phân tích: {type(exc).__name__}: {exc}", outcome=Outcome.ANALYSIS_ERROR)
        res.missing = [(role, label, S.real(src)) for role, label, src in res.missing]
        if res.status == FlowStatus.NOT_ANALYZED:
            if res.missing:
                srcs = {m[2] for m in res.missing}
                t0 = S.t_ref if S.t_ref else None
                last_t = max((S.rt(i) or 0) for i in range(1, md.msg_id)) if md.msg_id > 1 else t0
                gap = max(INCOMPLETE_GAP, SETTLE_MIN.get(md.msg_id, 0.0) if S.anchor is None else 0.0)
                if res.outcome == Outcome.RRC_CONFIRMED:
                    res.status = FlowStatus.INCOMPLETE
                    res.reason = "Chưa kiểm chứng được " + res.missing[0][1]
                elif all(S.log_ended(s, last_t, gap) for s in srcs):
                    res.status = FlowStatus.INCOMPLETE
                    res.reason = "log kết thúc trước khi thấy: " + "; ".join(f"[{m[0]}] {m[1]}" for m in res.missing)
                else:
                    res.status = FlowStatus.BLOCKED
                    res.reason = "thiếu bằng chứng: " + "; ".join(f"[{m[0]} @{LOG_FILES[m[2]]}] {m[1]}"
                                                                    for m in res.missing)
            else:
                lack = [role for role in KIND_NEEDS.get(md.kind, ()) if not res.ev(role)]
                if lack:
                    res.status = FlowStatus.BLOCKED
                    res.reason = f"bản tin {md.kind} thiếu bằng chứng {'/'.join(lack)}"
                else:
                    sends = [e.rec.mono for e in res.ev("SEND") if e.rec.mono is not None]
                    recvs = [e.rec.mono for e in res.ev("RECV") if e.rec.mono is not None]
                    if md.kind == "inter" and sends and recvs and min(sends) > max(recvs) + TOL:
                        res.warnings.append(f"thứ tự thời gian: gửi {min(sends):.6f} sau nhận {max(recvs):.6f}")
                    res.status = FlowStatus.WARN if res.warnings else FlowStatus.SUCCESS
        if res.status in (FlowStatus.BLOCKED, FlowStatus.INCOMPLETE):
            if md.msg_id == 57 and res.outcome == Outcome.RRC_CONFIRMED:
                continue
            halted = res
    classify_cell_change(S)
    annotate_replies(S)
    finalize_session(S)


def session_case(S: ProcedureSession) -> Optional[str]:
    """Trường hợp của phiên, biết sau khi CU-CP kiểm request (#8): fallback / same (cùng cell, DU giữ context: nhánh
    A, C) / other (khác cell, khác DU: nhánh B). None khi #8 chưa có kết luận đi tiếp."""
    r8 = S.by_id.get(8)
    if r8 is None or r8.status not in OK_STATUSES:
        return None
    if S.mode == "fallback":
        return "fallback"
    return "other" if S.ctx.branch == "B" else "same"


def case_skip_reason(S: ProcedureSession, path: str, case: str) -> Optional[str]:
    c = S.ctx
    here = {"fallback": f"phiên này fallback RRCSetup ({c.fallback_reason})",
            "same": "phiên này cùng cell: UE quay lại DU đang giữ context" + (" (nhánh C: quay về cell nguồn sau HO hỏng)"
                                                                            if c.branch == "C" else ""),
            "other": f"phiên này khác cell, khác DU ({LOG_FILES[S.du_old]} -> {LOG_FILES[S.du_new]})"}[case]
    if path == "fallback" and case != "fallback":
        return f"bước của trường hợp fallback; {here}"
    if path in ("reest", "same", "other") and case == "fallback":
        return f"bước của re-establishment; {here}, CU-CP không gửi RRCReestablishment"
    if path == "same" and case == "other":
        return f"bước của trường hợp cùng cell; {here}"
    if path == "other" and case == "same":
        return f"bước của trường hợp khác cell; {here}"
    return None


# Bằng chứng bắt buộc theo kind (ngoài những gì handler đòi): giữa hai node gNB cần cả hai phía; Uu và NGAP chỉ có
# phía gNB.
KIND_NEEDS = {"inter": ("SEND", "RECV"), "uu_ul": ("RECV",), "uu_dl": ("SEND",), "ngap_out": ("SEND",),
              "ngap_in": ("RECV",)}
KIND_ICON = {"inter": "⇄", "uu_ul": "↑", "uu_dl": "↓", "ngap_out": "↗", "ngap_in": "↙", "intra": "→", "self": "↻"}
OK_STATUSES = (FlowStatus.SUCCESS, FlowStatus.WARN, FlowStatus.FALLBACK)


def annotate_replies(S: ProcedureSession):
    """Ghi trạng thái bản tin về vào bản tin đi (REPLIES). Bản tin đi xuống UE chỉ có bằng chứng phía DU nên bản tin
    về là xác nhận duy nhất rằng UE đã nhận; thủ tục class 1 thiếu Response thì Response đó đã BLOCKED trong cùng
    bước."""
    for req, resp, text in REPLIES:
        rq, rs = S.by_id[req], S.by_id[resp]
        if rq.status in (FlowStatus.SKIPPED, FlowStatus.NOT_ANALYZED) or rs.status == FlowStatus.SKIPPED:
            continue
        rq.replies.append((resp, rs.status.value, text))


def classify_cell_change(S: ProcedureSession):
    """Cùng cell / khác cell: PCI cell cũ (physCellId trong request) so với PCI cell nhận request, cộng nhánh
    CU-CP. PCI cell mới lấy từ CU-CP ('Reestablishment update key pci=', hoặc 'Reestablishment request received
    (PCI N)' khi khác); thiếu cả hai thì để trống, không suy."""
    c = S.ctx
    if S.anchor is None:
        return
    t0 = S.anchor.t
    if c.pci_new is None:
        key = S.find(C, r'Reestablishment update key pci=(\d+)', t0 - TOL, t0 + 1.0)
        if key is not None:
            c.pci_new = int(key.g(1))
    if c.branch == "C":
        c.cell_change = CellChange.ROLLBACK
    elif c.branch == "B":
        c.cell_change = CellChange.OTHER_DU
    elif c.fallback_reason and c.fallback_reason.startswith("PCI khác trên cùng DU"):
        c.cell_change = CellChange.OTHER_CELL_SAME_DU
    elif c.pci_new is not None and c.pci is not None:
        if c.pci_new == c.pci:
            c.cell_change = CellChange.SAME_CELL
        else:
            c.cell_change = CellChange.OTHER_DU if S.du_new != S.du_old else CellChange.OTHER_CELL_SAME_DU


def cell_change_text(S: ProcedureSession) -> Optional[str]:
    """'khác cell, khác DU: PCI 0 (du.log) -> PCI 1 (du2.log)'."""
    c = S.ctx
    if c.cell_change is None:
        return None
    a = f"PCI {c.pci} ({LOG_FILES[S.du_old]})" if c.pci is not None else LOG_FILES[S.du_old]
    b = f"PCI {c.pci_new} ({LOG_FILES[S.du_new]})" if c.pci_new is not None else LOG_FILES[S.du_new]
    return f"{CELL_CHANGE_TEXT[c.cell_change]}: {a} -> {b}"


def finalize_session(S: ProcedureSession):
    for step in S.business_steps:
        rs = [S.by_id[i] for i in step.msg_ids]
        sts = [r.status for r in rs]
        if FlowStatus.BLOCKED in sts:
            step.status = StepStatus.FAIL
            step.failure_reason = next(r.reason for r in rs if r.status == FlowStatus.BLOCKED)
        elif FlowStatus.INCOMPLETE in sts or FlowStatus.NOT_ANALYZED in sts:
            step.status = StepStatus.INCOMPLETE
        elif all(s == FlowStatus.SKIPPED for s in sts):
            step.status = StepStatus.SKIPPED
        elif FlowStatus.FALLBACK in sts:
            step.status = StepStatus.FALLBACK
        elif FlowStatus.WARN in sts:
            step.status = StepStatus.WARN
        else:
            step.status = StepStatus.PASS
    error = next((r for r in S.results if r.outcome == Outcome.ANALYSIS_ERROR), None)
    blocked = error or next((r for r in S.results if r.status == FlowStatus.BLOCKED), None)
    gap = next((r for r in S.results if r.outcome == Outcome.RRC_CONFIRMED), None)
    incomplete = next((r for r in S.results if r.status == FlowStatus.INCOMPLETE and r is not gap), None)
    S.blocked_at = blocked or incomplete or gap
    if blocked is not None:
        step = S.get_step_for_msg(blocked.msg_def.msg_id)
        S.outcome = blocked.outcome or Outcome.FAILED
        tag = f"#{blocked.msg_def.msg_id} {blocked.name} (bước {step.step_id})"
        S.outcome_reason = f"{tag}: {blocked.reason}"
        if S.outcome == Outcome.FAILED:
            S.outcome_reason = f"FAILED_AT_STEP_{step.step_id} " + S.outcome_reason
    elif incomplete is not None:
        S.outcome = Outcome.INCOMPLETE
        S.outcome_reason = f"#{incomplete.msg_def.msg_id} {incomplete.name}: {incomplete.reason}"
    elif gap is not None:
        S.outcome = Outcome.RRC_CONFIRMED
        S.outcome_reason = (f"CU-CP đã nhận cả hai Complete. Thiếu log debug ở #{gap.msg_def.msg_id}. "
                            f"{gap.reason}.")
    elif S.mode == "fallback":
        S.outcome = Outcome.FALLBACK_RRCSETUP
        S.outcome_reason = S.ctx.fallback_reason or ""
    elif "late_ms" in S.r(45).details:
        S.outcome = Outcome.E1_LATE
        S.outcome_reason = f"#45 CU-UP xử lý muộn sau {S.r(45).details['late_ms']} ms. Chưa xác nhận phục hồi DRB."
    else:
        S.outcome = Outcome.SUCCESS
        nwarn = sum(1 for r in S.results if r.status == FlowStatus.WARN)
        S.outcome_reason = f"{nwarn} WARN" if nwarn else "đủ bằng chứng mọi bản tin"


def session_metrics(S: ProcedureSession) -> List[Tuple[str, Optional[float], str]]:
    c = S.ctx

    def d(a: str, b: str) -> Optional[float]:
        ta, tb = c.t(a), c.t(b)
        return round((tb - ta) * 1000, 3) if ta is not None and tb is not None else None

    return [
        ("t_req - t_ul_fail (DU mất UE cũ -> CU-CP nhận yêu cầu)", d("t_ul_fail", "t_req"), "ms"),
        ("t_rrc - t_req (ReestablishmentComplete)", d("t_req", "t_rrc"), "ms"),
        ("cfg_recovery_ms = t_cfg - t_req", d("t_req", "t_cfg"), "ms"),
        ("t_drb_rx - t_req (G-PDU UL đầu tiên tới CU-UP)", d("t_req", "t_drb_rx"), "ms"),
        ("drb_recovery_ms = t_drb - t_req", d("t_req", "t_drb"), "ms"),
    ]


# ==================================================================================================
# 9. VISUALIZER
# ==================================================================================================

_ANSI_ESCAPE = re.compile(r'\x1b\[[0-9;]*m')


class TerminalFlowVisualizer:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    GREEN = "\033[1;32m"
    RED = "\033[1;31m"
    GRAY = "\033[90m"
    YELLOW = "\033[1;33m"
    BLUE = "\033[1;34m"
    CYAN = "\033[1;36m"
    MAGENTA = "\033[1;35m"
    WHITE = "\033[1;37m"

    HEADERS = {
        Entity.UE: "[ UE ]",
        Entity.MAC: "[ MAC ]",
        Entity.RLC: "[ RLC ]",
        Entity.F1_DU: "[ F1AP/GTP ]",
        Entity.F1_CU: "[ F1AP ]",
        Entity.RRC: "[ RRC ]",
        Entity.PDCP_C: "[ PDCP-C ]",
        Entity.NGAP: "[ NGAP ]",
        Entity.E1_UP: "[ E1AP ]",
        Entity.PDCP_U: "[ PDCP-U ]",
    }
    GROUPS = (
        (" DU (oai-du) ", (Entity.MAC, Entity.RLC, Entity.F1_DU)),
        (" CU-CP (oai-cucp) ", (Entity.F1_CU, Entity.RRC, Entity.PDCP_C, Entity.NGAP)),
        (" CU-UP ", (Entity.E1_UP, Entity.PDCP_U)),
    )
    COLS = {Entity.UE: 6, Entity.MAC: 24, Entity.RLC: 38, Entity.F1_DU: 52, Entity.F1_CU: 72, Entity.RRC: 86,
            Entity.PDCP_C: 100, Entity.NGAP: 114, Entity.E1_UP: 134, Entity.PDCP_U: 148}
    TOTAL_WIDTH = 160

    STATUS_STYLE = {
        FlowStatus.SUCCESS: (GREEN, '─', "✔"),
        FlowStatus.WARN: (YELLOW, '─', "⚠"),
        FlowStatus.BLOCKED: (RED, '─', "✖"),
        FlowStatus.FALLBACK: (YELLOW, '─', "↺"),
        FlowStatus.SKIPPED: (GRAY, '·', "⊘"),
        FlowStatus.NOT_ANALYZED: (GRAY, '·', "·"),
        FlowStatus.INCOMPLETE: (DIM, '·', "…"),
    }
    STEP_STYLE = {
        StepStatus.PASS: (GREEN, "✔ PASS"),
        StepStatus.WARN: (YELLOW, "⚠ WARN"),
        StepStatus.FALLBACK: (YELLOW, "↺ FALLBACK"),
        StepStatus.FAIL: (RED, "✖ FAIL"),
        StepStatus.SKIPPED: (GRAY, "⊘ SKIPPED"),
        StepStatus.INCOMPLETE: (DIM, "· INCOMPLETE"),
    }
    OUTCOME_COLOR = {
        Outcome.SUCCESS: GREEN, Outcome.FALLBACK_RRCSETUP: YELLOW, Outcome.NO_REEST: RED,
        Outcome.DROPPED: RED, Outcome.FAILED: RED, Outcome.INCOMPLETE: DIM,
        Outcome.ANALYSIS_ERROR: RED, Outcome.E1_LATE: YELLOW, Outcome.RRC_CONFIRMED: YELLOW,
    }

    @classmethod
    def _lifeline(cls) -> str:
        s = list(' ' * cls.TOTAL_WIDTH)
        for c in cls.COLS.values():
            s[c] = '│'
        return "".join(s)

    @classmethod
    def _colored_lifeline(cls, color: str = "") -> str:
        return f"{color or cls.DIM}{cls._lifeline()}{cls.RESET}"

    @classmethod
    def _header_block(cls, S: Optional[ProcedureSession] = None) -> List[str]:
        top, label, conn = (list(' ' * cls.TOTAL_WIDTH) for _ in range(3))
        groups = list(cls.GROUPS)
        if S is not None and len([d for d in DU_SOURCES if S.az.records.get(d)]) > 1:
            groups[0] = (f" DU mới ({LOG_FILES[S.du_new]}) ", groups[0][1])
        for title, entities in groups:
            start, end = cls.COLS[entities[0]] - 8, cls.COLS[entities[-1]] + 8
            top[start:end + 1] = '╭' + '─' * (end - start - 1) + '╮'
            ts = (start + end) // 2 - len(title) // 2
            top[ts:ts + len(title)] = title
            label[start] = label[end] = '│'
            conn[start:end + 1] = '╰' + '─' * (end - start - 1) + '╯'
        for entity, text in cls.HEADERS.items():
            pos = cls.COLS[entity]
            st = pos - len(text) // 2
            label[st:st + len(text)] = text
            conn[pos] = '┬'
        return [f"{cls.BOLD}{cls.MAGENTA}{''.join(top)}{cls.RESET}",
                f"{cls.BOLD}{cls.CYAN}{''.join(label)}{cls.RESET}",
                f"{cls.CYAN}{''.join(conn)}{cls.RESET}"]

    @classmethod
    def _draw_arrow(cls, md: MessageDefinition, status: FlowStatus) -> List[str]:
        color, dash, _ = cls.STATUS_STYLE[status]
        live = status not in (FlowStatus.NOT_ANALYZED, FlowStatus.SKIPPED, FlowStatus.INCOMPLETE)
        if md.from_entity == md.to_entity:
            c = cls.COLS[md.from_entity]
            w = 12
            st = max(0, min(cls.TOTAL_WIDTH - w, c))
            s1, s2 = list(cls._lifeline()), list(cls._lifeline())
            for i, ch in enumerate('╭' + dash * (w - 2) + '╮'):
                s1[st + i] = ch
            for i, ch in enumerate(('◀' if live else '·') + dash * (w - 2) + '╯'):
                s2[st + i] = ch
            return [f"{color}{''.join(s1)}{cls.RESET}", f"{color}{''.join(s2)}{cls.RESET}"]
        cf, ct = cls.COLS[md.from_entity], cls.COLS[md.to_entity]
        s = list(cls._lifeline())
        lo, hi = min(cf, ct), max(cf, ct)
        dist = hi - lo - 1
        if cf < ct:
            arrow = dash * (dist - 1) + ('▶' if live else '·')
        else:
            arrow = ('◀' if live else '·') + dash * (dist - 1)
        for i in range(dist):
            s[lo + 1 + i] = arrow[i]
        return [f"{color}{''.join(s)}{cls.RESET}"]

    @classmethod
    def _render_detail_header(cls, S: ProcedureSession) -> List[str]:
        c = S.ctx
        oc = cls.OUTCOME_COLOR[S.outcome]
        az = S.az
        lines = [f"{cls.BOLD}{cls.CYAN}{'═' * cls.TOTAL_WIDTH}{cls.RESET}"]
        anchor_where = S.anchor.rec.where if S.anchor else "N/A"
        lines.append(f"{cls.BOLD}{cls.WHITE}  PROCEDURE #{S.session_id}  │  Outcome: {oc}{S.outcome.value}{cls.RESET}"
                     f"{cls.BOLD}{cls.WHITE}  │  Giờ ({tz_abbr()}): {cls.YELLOW}{S.timestamp}{cls.RESET}{cls.BOLD}{cls.WHITE}  │  "
                     f"t_req: {cls.CYAN}{c.t('t_req') or 'N/A'}{cls.RESET}{cls.BOLD}{cls.WHITE}  │  "
                     f"Anchor: {cls.CYAN}{anchor_where}{cls.RESET}")
        lines.append(f"{cls.BOLD}{cls.WHITE}  C-RNTI (old→new): {cls.CYAN}{hx(c.old_rnti)}→{hx(c.new_rnti)}{cls.RESET}"
                     f"{cls.BOLD}{cls.WHITE}  │  RLC UE ID: {cls.CYAN}{c.old_rnti}→{c.new_rnti}{cls.RESET}"
                     f"{cls.BOLD}{cls.WHITE}  │  DU UE F1AP ID (old→new): {cls.CYAN}{c.old_du_ue_id}→{c.du_ue_id}{cls.RESET}"
                     f"{cls.BOLD}{cls.WHITE}  │  CU UE ID: {cls.CYAN}{c.cu_ue_id}{cls.RESET}"
                     f"{cls.BOLD}{cls.WHITE}  │  Cell: {cls.CYAN}{cell_change_text(S) or f'PCI {c.pci}'}{cls.RESET}"
                     f"{cls.BOLD}{cls.WHITE}  │  Cause: {cls.CYAN}{c.cause}{cls.RESET}"
                     f"{cls.BOLD}{cls.WHITE}  │  Branch: {cls.CYAN}{c.branch}{cls.RESET}")
        lines.append(f"  {oc}{S.outcome_reason}{cls.RESET}")
        lines.append(f"  {cls.DIM}UE: không có log; bản tin Uu chỉ thấy ở DU (↑ DU nhận, ↓ DU gửi, xác nhận bằng bản tin về). "
                     f"NGAP chỉ thấy ở CU-CP (↗ gửi AMF, ↙ AMF gửi).{cls.RESET}")
        for text, hit in S.context_notes:
            lines.append(f"  {cls.DIM}Ngữ cảnh: {text}: {hit.rec.where} {hit.rec.short(70)}{cls.RESET}")
        lines.append(f"{cls.BOLD}{cls.CYAN}{'═' * cls.TOTAL_WIDTH}{cls.RESET}")
        lines.extend(cls._header_block(S))
        return lines

    @classmethod
    def _render_step_summary_table(cls, S: ProcedureSession) -> List[str]:
        col_w = [4, 44, 14, 48, 12]
        def row(cells, colors=None):
            out = []
            for i, (w, text) in enumerate(zip(col_w, cells)):
                cell = f"{text:<{w}}"[:w]
                out.append(f"{colors[i] if colors else ''}{cell}{cls.RESET if colors else ''}")
            return "  " + cls.CYAN + "│ " + cls.RESET + (cls.CYAN + " │ " + cls.RESET).join(out) + cls.CYAN + " │" + cls.RESET
        bar = lambda l, m, r: "  " + cls.BOLD + cls.CYAN + l + m.join("─" * (w + 2) for w in col_w) + r + cls.RESET
        lines = ["", f"  {cls.BOLD}{cls.WHITE}BUSINESS STEPS SUMMARY ({len(S.business_steps)} STEPS, OAI {OAI_TAG}, chỉ log gNB):{cls.RESET}",
                 bar("┌", "┬", "┐"), row(["#", "BUSINESS STEP", "MSG RANGE", "ANCHOR", "STATUS"],
                                       [cls.WHITE] * 5), bar("├", "┼", "┤")]
        for st in S.business_steps:
            color, icon = cls.STEP_STYLE[st.status]
            lines.append(row([str(st.step_id), st.name, cls._message_range(st.msg_ids), st.anchor, icon],
                             ["", "", "", "", color]))
        lines.append(bar("└", "┴", "┘"))
        return lines

    @staticmethod
    def _message_range(msg_ids: List[int]) -> str:
        runs, start, end = [], msg_ids[0], msg_ids[0]
        for m in msg_ids[1:]:
            if m == end + 1:
                end = m
            else:
                runs.append(f"#{start}" if start == end else f"#{start}-#{end}")
                start = end = m
        runs.append(f"#{start}" if start == end else f"#{start}-#{end}")
        return ", ".join(runs)

    @classmethod
    def _render_metrics(cls, S: ProcedureSession) -> List[str]:
        lines = [f"  {cls.BOLD}{cls.WHITE}MEASUREMENTS (cột monotonic chung, ms):{cls.RESET}"]
        for name, val, unit in session_metrics(S):
            v = f"{val:.3f} {unit}" if val is not None else "N/A (thiếu mốc, không suy từ ping)"
            lines.append(f"    {name:<52} {cls.CYAN}{v}{cls.RESET}")
        marks = ", ".join(f"{k}={v:.6f}" for k, v in sorted(S.ctx.marks.items(), key=lambda kv: kv[1]))
        lines.append(f"    {cls.DIM}mốc: {marks}{cls.RESET}")
        return lines

    @classmethod
    def _render_detail_body(cls, S: ProcedureSession, verbose: bool = False) -> List[str]:
        lines: List[str] = []
        for res in S.results:
            md = res.msg_def
            step = S.get_step_for_msg(md.msg_id)
            if step and md.msg_id == step.msg_ids[0]:
                color, icon = cls.STEP_STYLE[step.status]
                title = f"─── STEP {step.step_id}: {step.name} ({cls._message_range(step.msg_ids)}) "
                tag = f"[{icon}]"
                bar_len = max(4, cls.TOTAL_WIDTH - len(title) - len(tag) - 1)
                lines.append(cls._colored_lifeline())
                lines.append(f"{cls.BOLD}{cls.YELLOW}{title}{'─' * bar_len} {color}{tag}{cls.RESET}")
            lines.append(cls._colored_lifeline())
            lines.extend(cls._draw_arrow(md, res.status))
            color, _, icon = cls.STATUS_STYLE[res.status]
            first = res.first
            ts = f"[{first.rec.mono:.6f}]" if first and first.rec.mono is not None else "[N/A]"
            where = f"({first.rec.where})" if first else ""
            kind = KIND_ICON[md.kind]
            head = f"  {cls.BOLD}{color}#{md.msg_id:<2}{cls.RESET} {kind} {cls.DIM}{ts}{cls.RESET}  {color}{res.name}{cls.RESET}"
            if res.status in (FlowStatus.SUCCESS,):
                lines.append(f"{head}  {cls.GRAY}{where}{cls.RESET}")
            elif res.status == FlowStatus.WARN:
                lines.append(f"{head}  {cls.YELLOW}[WARN: {'; '.join(res.warnings)[:110]}]{cls.RESET}  "
                             f"{cls.GRAY}{where}{cls.RESET}")
            elif res.status == FlowStatus.FALLBACK:
                lines.append(f"{head}  {cls.YELLOW}[{res.reason}]{cls.RESET}  {cls.GRAY}{where}{cls.RESET}")
            elif res.status == FlowStatus.SKIPPED:
                lines.append(f"  {cls.DIM}#{md.msg_id:<2} {kind} {res.name}  [SKIPPED: {res.reason}]{cls.RESET}")
            elif res.status == FlowStatus.BLOCKED:
                lines.append(f"{head}  {cls.RED}[BLOCKED{' ' + res.outcome.value if res.outcome else ''}]{cls.RESET}  "
                             f"{cls.GRAY}{where}{cls.RESET}")
                lines.append(f"     {cls.RED}{res.reason}{cls.RESET}")
                if res.branch_ref:
                    lines.append(f"     {cls.RED}[SRC: {res.branch_ref}]{cls.RESET}")
            elif res.status == FlowStatus.INCOMPLETE:
                lines.append(f"  {cls.DIM}#{md.msg_id:<2} {kind} {res.name}  [INCOMPLETE: {res.reason}]{cls.RESET}")
            else:
                lines.append(f"  {cls.GRAY}#{md.msg_id:<2} {kind} {res.name}  [NOT ANALYZED]{cls.RESET}")
            if verbose and res.status not in (FlowStatus.NOT_ANALYZED, FlowStatus.SKIPPED):
                for e in res.evidence:
                    t = f"{e.rec.mono:.6f}" if e.rec.mono is not None else "-"
                    xer = f"  ⟨{e.xer.label()}⟩" if e.xer else ""
                    lines.append(f"       {cls.CYAN}{e.role:<4}{cls.RESET} {cls.GRAY}{e.rec.where:<14} {t}{cls.RESET} "
                                 f"{cls.DIM}{e.rec.code_ref}{cls.RESET} {e.label}: {e.rec.short(90)}{xer}")
                for role, label, src in res.missing:
                    lines.append(f"       {cls.RED}{role:<4} THIẾU @{LOG_FILES[src]}: {label}{cls.RESET}")
                if res.details:
                    det = ", ".join(f"{k}={v}" for k, v in res.details.items())
                    lines.append(f"       {cls.DIM}details: {det}{cls.RESET}")
                for w in res.warnings:
                    lines.append(f"       {cls.YELLOW}warn: {w}{cls.RESET}")
                for resp, st, text in res.replies:
                    lines.append(f"       {cls.CYAN}về: #{resp} {st}{cls.RESET} {cls.DIM}({text}){cls.RESET}")
                lines.append(f"       {cls.DIM}[SRC: {' | '.join(res.src)}]{cls.RESET}")
                if md.branches:
                    lines.append(f"       {cls.DIM}[NHÁNH: {' | '.join(md.branches)}]{cls.RESET}")
            if res.status in (FlowStatus.BLOCKED, FlowStatus.INCOMPLETE):
                lines.append(cls._colored_lifeline())
                msg = " [!] FLOW HALTED — các bản tin sau NOT ANALYZED "
                pad = cls.TOTAL_WIDTH - len(msg) - 4
                lines.append(f"{cls.RED}  ╔{'═' * (cls.TOTAL_WIDTH - 4)}╗{cls.RESET}")
                lines.append(f"{cls.RED}  ║{'─' * (pad // 2)}{msg}{'─' * (pad - pad // 2)}║{cls.RESET}")
                lines.append(f"{cls.RED}  ╚{'═' * (cls.TOTAL_WIDTH - 4)}╝{cls.RESET}")
        lines.append(cls._colored_lifeline())
        lines.append("")
        lines.extend(cls._render_metrics(S))
        lines.append(f"  {cls.DIM}Ghi chú: {DOC_DEVIATIONS}{cls.RESET}")
        return lines

    @classmethod
    def render_detail_lines(cls, S: ProcedureSession, verbose: bool = False) -> List[str]:
        return [""] + cls._render_step_summary_table(S) + cls._render_detail_header(S) + cls._render_detail_body(S, verbose)

    @classmethod
    def render_summary(cls, az: ReestablishmentFlowAnalyzer) -> List[str]:
        lines = ["", f"{cls.BOLD}{cls.CYAN}{'═' * 120}{cls.RESET}",
                 f"{cls.BOLD}{cls.CYAN}    📡  OAI {OAI_TAG} RRC RE-ESTABLISHMENT ANALYZER (split CU-CP/CU-UP/DU, "
                 f"{len(cls.COLS)} lifelines){cls.RESET}",
                 f"{cls.BOLD}{cls.CYAN}{'═' * 120}{cls.RESET}"]
        for src in Source:
            p = az.paths.get(src)
            if src == Source.DU2 and not p:
                continue
            lines.append(f"  {cls.BOLD}{LOG_FILES[src]:<9}{cls.RESET}: {cls.MAGENTA}{p or 'None'}{cls.RESET}")
        lines.append(f"  {cls.BOLD}{az.statistics_summary()}{cls.RESET}")
        for n in az.notes:
            lines.append(f"  {cls.YELLOW}! {n}{cls.RESET}")
        counts: Dict[Outcome, int] = {}
        for s in az.sessions:
            counts[s.outcome] = counts.get(s.outcome, 0) + 1
        lines.append(f"  {cls.BOLD}Procedures{cls.RESET}: {len(az.sessions)} ("
                     + ", ".join(f"{cls.OUTCOME_COLOR[o]}{n} {o.value}{cls.RESET}" for o, n in counts.items()) + ")")
        lines.append(f"{cls.DIM}  {'─' * 118}{cls.RESET}")
        lines.append(f"  {cls.BOLD}{cls.CYAN}{'#':<4}{'OUTCOME':<20}{'TIME ' + tz_abbr():<17}{'RNTI':<12}{'cfg_ms':>9}{'drb_ms':>10}  {'CELL':<20}"
                     f"DETAILS{cls.RESET}")
        lines.append(f"{cls.DIM}  {'─' * 118}{cls.RESET}")
        for s in az.sessions:
            m = {k: v for k, v, _ in session_metrics(s)}
            cfg = m.get("cfg_recovery_ms = t_cfg - t_req")
            drb = m.get("drb_recovery_ms = t_drb - t_req")
            oc = cls.OUTCOME_COLOR[s.outcome]
            lines.append(f"  {s.session_id:<4}{oc}{s.outcome.value:<20}{cls.RESET}{s.timestamp:<17}"
                         f"{hx(s.ctx.old_rnti) + '→' + hx(s.ctx.new_rnti):<12}"
                         f"{(f'{cfg:.1f}' if cfg is not None else '-'):>9}{(f'{drb:.1f}' if drb is not None else '-'):>10}  "
                         f"{CELL_CHANGE_TEXT.get(s.ctx.cell_change, '-'):<20}"
                         f"{oc}{s.outcome_reason[:120]}{cls.RESET}")
        lines.append(f"{cls.DIM}  {'─' * 118}{cls.RESET}")
        return lines

    @classmethod
    def render(cls, az: ReestablishmentFlowAnalyzer, verbose: bool = False, interactive: bool = True,
               only: Optional[int] = None):
        summary = cls.render_summary(az)
        sessions = [s for s in az.sessions if only is None or s.session_id == only]
        if not interactive:
            print("\n".join(summary))
            for s in sessions:
                print("\n".join(cls.render_detail_lines(s, verbose)))
            return
        while True:
            print("\n".join(summary))
            try:
                choice = input(f"  Chọn phiên (1-{len(az.sessions)}), 'v<n>' chi tiết bằng chứng, q thoát: ").strip()
            except EOFError:
                return
            if choice.lower() in ("q", "quit", ""):
                return
            vb = choice.lower().startswith("v")
            num = choice[1:] if vb else choice
            if not num.isdigit() or not 1 <= int(num) <= len(az.sessions):
                continue
            text = "\n".join(cls.render_detail_lines(az.sessions[int(num) - 1], vb or verbose))
            pager = shutil.which("less")
            if pager:
                subprocess.run([pager, "-R", "-S"], input=text.encode())
            else:
                print(text)


def write_report(az: ReestablishmentFlowAnalyzer, out: Optional[str] = None) -> Path:
    """Báo cáo verbose (không màu) + dòng log gốc của mọi bằng chứng."""
    if out:
        path = Path(out)
    else:
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        path = Path.cwd() / f"reest_oai_report_{stamp}.log"
    with path.open("w", encoding="utf-8") as fh:
        for line in TerminalFlowVisualizer.render_summary(az):
            fh.write(_ANSI_ESCAPE.sub('', line) + "\n")
        for s in az.sessions:
            for line in TerminalFlowVisualizer.render_detail_lines(s, verbose=True):
                fh.write(_ANSI_ESCAPE.sub('', line) + "\n")
            fh.write(f"\nPROCEDURE_EVIDENCE #{s.session_id}\n")
            for res in s.results:
                for e in res.evidence:
                    md = res.msg_def
                    fh.write(f"MSG #{md.msg_id:02d} {res.status.value:<8} {e.role:<4} {md.from_entity.value}->"
                             f"{md.to_entity.value} {e.rec.where}: {e.rec.raw.strip()}\n")
    return path


# ==================================================================================================
# 10. MAIN
# ==================================================================================================

def resolve_paths(args) -> Dict[Source, Optional[str]]:
    paths: Dict[Source, Optional[str]] = {s: None for s in Source}
    if args.run_dir:
        d = Path(args.run_dir)
        if not d.is_dir():
            raise SystemExit(f"[ERROR] không phải thư mục run: {d}")
        if (d / "gnb.log").exists() and not (d / "cucp.log").exists():
            raise SystemExit("[ERROR] run monolithic (gnb.log): không có F1AP/E1AP, ngoài phạm vi tool (chỉ lab split)")
        for src, name in LOG_FILES.items():
            if (d / name).is_file():
                paths[src] = str(d / name)
    for src, val in ((Source.DU, args.du), (Source.DU2, getattr(args, "du2", None)), (Source.CUCP, args.cucp),
                     (Source.CUUP, args.cuup)):
        if val:
            paths[src] = val
    missing = [LOG_FILES[s] for s in (Source.DU, Source.CUCP, Source.CUUP) if not paths[s]]
    if missing:
        raise SystemExit(f"[ERROR] thiếu log: {', '.join(missing)} (cần đủ DU, CU-CP, CU-UP)")
    return paths


def capture_status(az: "ReestablishmentFlowAnalyzer") -> str:
    """Trạng thái cho vòng thu log của lab.sh. final=1 khi có ít nhất một phiên và mọi phiên đã có kết luận cuối
    (không còn INCOMPLETE). Kết luận "chặn" đã chờ đủ --gap giây nên không bị chốt sớm khi log đang chạy."""
    outs = [s.outcome.value for s in az.sessions]
    final = bool(outs) and not {Outcome.INCOMPLETE.value, Outcome.ANALYSIS_ERROR.value}.intersection(outs)
    return f"sessions={len(outs)} final={int(final)} outcomes={','.join(outs) or '-'}"


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Phân tích luồng RRC re-establishment của OAI 2026.w47 (lab split).")
    ap.add_argument("run_dir", nargs="?", help="thư mục run (du.log, [du2.log], cucp.log, cuup.log); ue.log, core.log "
                                               "bị bỏ qua: tool chỉ dùng log gNB")
    ap.add_argument("--du")
    ap.add_argument("--du2", help="log DU thứ hai (lab 2 DU); không bắt buộc")
    ap.add_argument("--cucp")
    ap.add_argument("--cuup")
    ap.add_argument("--log", action="store_true", help="ghi báo cáo verbose ra file, không mở giao diện")
    ap.add_argument("--out", help="đường dẫn file báo cáo cho --log")
    ap.add_argument("--print", dest="do_print", action="store_true", help="in toàn bộ ra stdout (không hỏi)")
    ap.add_argument("--session", type=int, help="chỉ in phiên này (với --print)")
    ap.add_argument("--verbose", "-v", action="store_true", help="in bằng chứng, IE, [SRC] của từng bản tin")
    ap.add_argument("--tz", help="múi giờ hiển thị (IANA, ví dụ Asia/Ho_Chi_Minh, UTC); mặc định REEST_TZ "
                                 "hoặc múi giờ của máy")
    ap.add_argument("--check", action="store_true",
                    help="dùng khi đang thu log (lab.sh): in một dòng 'sessions=N final=0|1 outcomes=...'")
    ap.add_argument("--gap", type=float, default=INCOMPLETE_GAP,
                    help=f"bản tin thiếu chỉ bị coi là chặn khi log DU đã chạy quá bằng chứng cuối số giây này "
                         f"(mặc định {INCOMPLETE_GAP}; lab.sh dùng CAPTURE_WAIT khi đang thu)")
    args = ap.parse_args(argv)
    globals()["INCOMPLETE_GAP"] = args.gap
    try:
        set_display_tz(args.tz)
    except ValueError as exc:
        raise SystemExit(f"[ERROR] {exc}")
    paths = resolve_paths(args)
    az = ReestablishmentFlowAnalyzer(paths)
    az.run_analysis()
    if args.check:
        print(capture_status(az))
        return 0
    if not az.sessions:
        print("[INFO] Không thấy phiên re-establishment nào trong log.")
        print(az.statistics_summary())
        return 0
    if args.log:
        path = write_report(az, args.out)
        print("\n".join(_ANSI_ESCAPE.sub('', l) for l in TerminalFlowVisualizer.render_summary(az)))
        print(f"Report written to {path}")
        return 0
    interactive = not args.do_print and sys.stdin.isatty() and sys.stdout.isatty()
    TerminalFlowVisualizer.render(az, verbose=args.verbose, interactive=interactive, only=args.session)
    return 0


if __name__ == "__main__":
    sys.exit(main())
