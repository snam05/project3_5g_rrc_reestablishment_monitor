"""Đọc checkout OAI 2026.w47 (lab/upstream/openairinterface5g): mọi lệnh LOG và chuỗi định dạng của nó.

Dùng để kiểm mỗi dòng log trong branches.py đúng là dòng mà lệnh LOG ở file:dòng ghi kèm có thể in ra.
"""

import bisect
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OAI = ROOT / "lab" / "upstream" / "openairinterface5g"
SRC_DIRS = ("openair1", "openair2", "openair3", "executables", "common", "radio", "nfapi")

PRI = {f"PRI{c}{n}": c for c in "diuxXo" for n in ("8", "16", "32", "64", "PTR", "MAX")}
PRI.update({"PRIu64": "lu", "PRId64": "ld", "PRIx64": "lx", "PRIX64": "lX", "PRIi64": "li"})
RE_DEFINE = re.compile(r'^[ \t]*#[ \t]*define[ \t]+(\w+)(\(([^)]*)\))?[ \t]*((?:[^\n\\]|\\\n|\\.)*)', re.M)
RE_STR = re.compile(r'(?:u8|L|u|U)?"((?:[^"\\\n]|\\.)*)"')
RE_SPEC = re.compile(r'%([-+ #0]*)(\*|\d+)?(?:\.(\*|\d+))?(hh|h|ll|l|L|q|j|z|t)?([diouxXeEfFgGaAcspn%])')
CALL_NAMES = re.compile(r'\b(\w*LOG\w*|printf|fprintf)\s*\(')


def c_unescape(s: str) -> str:
    def rep(m):
        e = m.group(1)
        return {"n": "\n", "t": "\t", "r": "", "\\": "\\", '"': '"', "'": "'", "0": ""}.get(e[0], e) \
            if not e.startswith("x") else chr(int(e[1:], 16))
    return re.sub(r'\\(x[0-9a-fA-F]{1,2}|.)', rep, s)


def split_args(text: str, i: int):
    """text[i] == '(' -> (danh sách đối số thô, vị trí sau ')')."""
    depth, args, cur, j = 0, [], [], i
    while j < len(text):
        ch = text[j]
        if ch in "\"'":
            q, k = ch, j + 1
            while k < len(text) and text[k] != q:
                k += 2 if text[k] == "\\" else 1
            cur.append(text[j:k + 1])
            j = k + 1
            continue
        if text.startswith("//", j):
            j = text.find("\n", j)
            continue
        if text.startswith("/*", j):
            j = text.find("*/", j) + 2
            continue
        if ch == "(":
            depth += 1
            if depth == 1:
                j += 1
                continue
        elif ch == ")":
            depth -= 1
            if depth == 0:
                args.append("".join(cur))
                return args, j + 1
        elif ch == "," and depth == 1:
            args.append("".join(cur))
            cur = []
            j += 1
            continue
        cur.append(ch)
        j += 1
    return args, j


class Oai:
    """Mọi lệnh log của checkout OAI: (file, dòng đầu, dòng cuối, hàm gọi, chuỗi định dạng)."""

    def __init__(self, root: Path):
        self.root = root
        self.files = {}
        for d in SRC_DIRS:
            for p in (root / d).rglob("*"):
                if p.suffix in (".c", ".cpp", ".h", ".hpp") and p.is_file():
                    self.files[str(p.relative_to(root))] = p.read_text(errors="replace")
        self.str_macros = {}
        self.wrappers = {}  # tên -> (vị trí đối số fmt, tiền tố, hậu tố)
        for text in self.files.values():
            for m in RE_DEFINE.finditer(text):
                name, params, body = m.group(1), m.group(3), m.group(4).replace("\\\n", " ")
                if params is None:
                    toks = re.findall(r'"(?:[^"\\]|\\.)*"|\w+|\S', body)
                    if toks and all(t.startswith('"') or re.fullmatch(r'\w+', t) for t in toks) and \
                            any(t.startswith('"') for t in toks):
                        self.str_macros.setdefault(name, toks)
                else:
                    self._wrapper(name, [p.strip() for p in params.split(",")], body)
        self.sites = []
        for rel, text in self.files.items():
            line_at = _line_index(text)
            for m in CALL_NAMES.finditer(text):
                name = m.group(1)
                args, end = split_args(text, m.end() - 1)
                fmt = self._format(name, args)
                if fmt is None:
                    continue
                self.sites.append((rel, line_at(m.start()), line_at(end), name, fmt))

    def _wrapper(self, name, params, body):
        m = CALL_NAMES.search(body)
        if not m:
            return
        args, _ = split_args(body, m.end() - 1)
        for a in args:
            toks = re.findall(r'"(?:[^"\\]|\\.)*"|\w+|\S', a)
            if not toks or not all(t.startswith('"') or re.fullmatch(r'\w+', t) for t in toks):
                continue
            fmt_param = [t for t in toks if t in params]
            if len(fmt_param) != 1:
                continue
            k = toks.index(fmt_param[0])
            self.wrappers[name] = (params.index(fmt_param[0]), toks[:k], toks[k + 1:])
            return

    def expand(self, toks, depth=0) -> str:
        out = []
        for t in toks:
            if t.startswith('"'):
                out.append(c_unescape(RE_STR.fullmatch(t).group(1)) if RE_STR.fullmatch(t) else "%s")
            elif t in PRI:
                out.append(PRI[t])
            elif t in self.str_macros and depth < 5:
                out.append(self.expand(self.str_macros[t], depth + 1))
            else:
                out.append("%s")  # macro/biến không biết: coi là chuỗi bất kỳ
        return "".join(out)

    def _format(self, name, args):
        if name in self.wrappers:
            k, pre, post = self.wrappers[name]
            if k >= len(args):
                return None
            toks = _str_tokens(args[k])
            return None if toks is None else self.expand(pre) + self.expand(toks) + self.expand(post)
        for a in args:
            toks = _str_tokens(a)
            if toks is not None:
                return self.expand(toks)
        return None


def _str_tokens(arg: str):
    toks = re.findall(r'(?:u8|L)?"(?:[^"\\]|\\.)*"|\w+|\S', arg)
    if toks and any(t.endswith('"') for t in toks) and all(t.endswith('"') or re.fullmatch(r'\w+', t) for t in toks):
        return toks
    return None


def _line_index(text: str):
    starts = [0] + [m.end() for m in re.finditer("\n", text)]

    return lambda pos: bisect.bisect_right(starts, pos)


def fmt_to_regex(fmt: str) -> str:
    """Chuỗi định dạng printf -> regex của mọi chuỗi nó có thể in ra (một dòng)."""
    fmt = fmt.rstrip("\n")
    out, i = [], 0
    for m in RE_SPEC.finditer(fmt):
        out.append(re.escape(fmt[i:m.start()]))
        flags, conv = m.group(1), m.group(5)
        pad = "[ 0]*"
        if conv in "di":
            out.append(pad + r"[-+ ]?\d+")
        elif conv in "uo":
            out.append(pad + r"\d+")
        elif conv in "xX":
            out.append(pad + ("(?:0[xX])?" if "#" in flags else "") + "[0-9a-fA-F]+")
        elif conv in "eEfFgGaA":
            out.append(pad + r"[-+ ]?(?:[0-9.eE+-]+|inf|nan)")
        elif conv == "c":
            out.append(".")
        elif conv == "s":
            out.append(".*")
        elif conv == "p":
            out.append(r"\S+")
        elif conv == "%":
            out.append("%")
        i = m.end()
    out.append(re.escape(fmt[i:]))
    # Dòng log là một dòng: phần trước/sau '\n' trong định dạng nằm ở dòng khác, thay bằng ký tự bất kỳ.
    return "".join(out).replace("\\\n", ".*")


# ==================================================================================================
# 3. Trích mẫu tìm, vị trí [SRC] và XER từ reest_oai.py (AST, không chạy)
# ==================================================================================================


_OAI = None


def oai() -> "Oai":
    global _OAI
    if _OAI is None:
        _OAI = Oai(OAI)
    return _OAI


def site_at(rel_suffix: str, line: int):
    """Lệnh LOG bắt đầu ở file (hậu tố đường dẫn) : dòng -> (rel, dòng đầu, dòng cuối, tên lệnh, định dạng)."""
    hits = [s for s in oai().sites if s[0].endswith(rel_suffix) and s[1] == line]
    return hits[0] if len(hits) == 1 else None
