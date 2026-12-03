"""Đối chiếu mọi mẫu tìm log của reest_oai.py với mã OAI 2026.w47 (75d439d) trong lab/upstream/openairinterface5g.

Kiểm 4 điều, không cần dựng kịch bản:
  1. Mỗi regex tool dùng để tìm dòng log (find/find_all/until_next/has_pattern, bảng BR_*), tách theo từng nhánh
     "|" ở mức ngoài cùng, phải khớp được chuỗi do ít nhất một lệnh LOG_* (kể cả macro bọc như RRCLOG_W,
     LOG_UE_DL_EVENT) trong mã OAI in ra. Cách kiểm: giao ngôn ngữ của regex tool với ngôn ngữ của chuỗi định dạng
     printf (%d -> số, %x -> hex, %s -> chuỗi bất kỳ ...) bằng tích hai NFA; không đoán bằng mắt.
  2. Vị trí [SRC] "file:dòng" ghi trong tool phải tồn tại; ở bảng nhánh BR_* phải trỏ đúng lệnh LOG khớp mẫu.
  3. XER: procedureCode, mã IE, tên trường và tên bản tin RRC tool dùng phải có trong file ASN.1 của OAI.
  4. Log thật (lab/runs): dòng nào khớp mẫu thì cột (func:line) OAI in ra phải rơi vào một lệnh LOG khớp mẫu đó.

    python3 -m unittest discover -s tools/reest_oai/tests          # chạy như test (bỏ qua nếu chưa có checkout)
    python3 tools/reest_oai/tests/test_oai_source.py --report      # in bảng chi tiết từng mẫu
"""

import ast
import os
import re
import sys
import unittest
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

try:
    from re import _parser as sre_parse, _constants as sre_c  # Python >= 3.11
except ImportError:  # pragma: no cover
    import sre_parse
    import sre_constants as sre_c

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "reest_oai.py"
ROOT = HERE.parents[2]
OAI = ROOT / "lab" / "upstream" / "openairinterface5g"
RUNS = ROOT / "lab" / "runs"
sys.path.insert(0, str(HERE.parent))
import reest_oai as ro  # noqa: E402

SRC_DIRS = ("openair1", "openair2", "openair3", "executables", "common", "radio", "nfapi")
# has_pattern tìm trên cả dòng thô (tiêu đề "[GTPU] D" của log OAI), không phải chuỗi định dạng: kiểm bằng log thật.
HEADER_FUNCS = {"has_pattern"}


# ==================================================================================================
# 1. Regex -> NFA (tập con cú pháp tool dùng), ký tự biểu diễn bằng bitmask trên bảng chữ ASCII
# ==================================================================================================

ALPHA = [9] + list(range(32, 127))
ALL = 0
for _c in ALPHA:
    ALL |= 1 << _c


def _mask(pred) -> int:
    m = 0
    for c in ALPHA:
        if pred(chr(c)):
            m |= 1 << c
    return m


CAT = {
    sre_c.CATEGORY_DIGIT: _mask(str.isdigit),
    sre_c.CATEGORY_NOT_DIGIT: ALL & ~_mask(str.isdigit),
    sre_c.CATEGORY_WORD: _mask(lambda ch: ch.isalnum() or ch == "_"),
    sre_c.CATEGORY_NOT_WORD: ALL & ~_mask(lambda ch: ch.isalnum() or ch == "_"),
    sre_c.CATEGORY_SPACE: _mask(str.isspace),
    sre_c.CATEGORY_NOT_SPACE: ALL & ~_mask(str.isspace),
}
NOT_NL = ALL  # bảng chữ không có '\n': '.' khớp mọi ký tự


class NFA:
    def __init__(self):
        self.trans = []   # state -> [(mask, dst)]
        self.eps = []     # state -> [(kind, dst)]  kind: None | 'BEGIN' | 'END'
        self.lenient = set()  # cú pháp bỏ qua (\b, lookaround): kiểm lỏng hơn, không chặt hơn

    def new(self) -> int:
        self.trans.append([])
        self.eps.append([])
        return len(self.trans) - 1


def _set_mask(items) -> int:
    m, neg = 0, False
    for op, av in items:
        if op is sre_c.NEGATE:
            neg = True
        elif op is sre_c.LITERAL:
            if av < 128:
                m |= 1 << av
        elif op is sre_c.RANGE:
            for c in range(av[0], min(av[1], 127) + 1):
                m |= 1 << c
        elif op is sre_c.CATEGORY:
            m |= CAT[av]
        else:
            raise NotImplementedError(op)
    return (ALL & ~m) if neg else (m & ALL)


def _build(nfa: NFA, items, s: int) -> int:
    """Nối các phần tử regex từ trạng thái s, trả trạng thái cuối."""
    for op, av in items:
        if op is sre_c.LITERAL:
            t = nfa.new()
            nfa.trans[s].append(((1 << av) if av < 128 else 0, t))
            s = t
        elif op is sre_c.NOT_LITERAL:
            t = nfa.new()
            nfa.trans[s].append((ALL & ~(1 << av), t))
            s = t
        elif op is sre_c.ANY:
            t = nfa.new()
            nfa.trans[s].append((NOT_NL, t))
            s = t
        elif op is sre_c.IN:
            t = nfa.new()
            nfa.trans[s].append((_set_mask(av), t))
            s = t
        elif op is sre_c.SUBPATTERN:
            s = _build(nfa, av[-1], s)
        elif op is sre_c.BRANCH:
            end = nfa.new()
            for alt in av[1]:
                a = nfa.new()
                nfa.eps[s].append((None, a))
                nfa.eps[_build(nfa, alt, a)].append((None, end))
            s = end
        elif op in (sre_c.MAX_REPEAT, sre_c.MIN_REPEAT, getattr(sre_c, "POSSESSIVE_REPEAT", None)):
            lo, hi, sub = av
            for _ in range(lo):
                s = _build(nfa, sub, s)
            if hi == sre_c.MAXREPEAT or hi - lo > 16:
                loop = nfa.new()
                nfa.eps[s].append((None, loop))
                nfa.eps[_build(nfa, sub, loop)].append((None, loop))
                s = loop
            else:
                end = nfa.new()
                nfa.eps[s].append((None, end))
                for _ in range(hi - lo):
                    s = _build(nfa, sub, s)
                    nfa.eps[s].append((None, end))
                s = end
        elif op is sre_c.AT:
            t = nfa.new()
            if av in (sre_c.AT_BEGINNING, sre_c.AT_BEGINNING_STRING):
                nfa.eps[s].append(("BEGIN", t))
            elif av in (sre_c.AT_END, sre_c.AT_END_STRING):
                nfa.eps[s].append(("END", t))
            else:  # \b, \B: bỏ qua (lỏng hơn)
                nfa.lenient.add("\\b")
                nfa.eps[s].append((None, t))
            s = t
        elif op in (sre_c.ASSERT, sre_c.ASSERT_NOT):
            nfa.lenient.add("lookaround")
        else:
            raise NotImplementedError(f"regex op {op}")
    return s


@lru_cache(maxsize=None)
def compile_nfa(pattern: str):
    nfa = NFA()
    start = nfa.new()
    end = _build(nfa, sre_parse.parse(pattern), start)
    return nfa, start, end


def _closure(nfa: NFA, states, at_begin: bool, f_final: bool):
    out, stack = set(states), list(states)
    while stack:
        s = stack.pop()
        for kind, t in nfa.eps[s]:
            if kind == "BEGIN" and not at_begin:
                continue
            if kind == "END" and not f_final:
                continue
            if t not in out:
                out.add(t)
                stack.append(t)
    return frozenset(out)


def intersects(tool_rx: str, fmt_rx: str) -> bool:
    """Có chuỗi s do định dạng OAI sinh ra (fullmatch fmt_rx) mà re.search(tool_rx, s) khớp?"""
    pn, ps, pe = compile_nfa(tool_rx)
    fn, fs, fe = compile_nfa(fmt_rx)
    # Phía tool: tìm ở bất kỳ vị trí nào = vòng ALL trước trạng thái bắt đầu.
    f0 = _closure(fn, {fs}, True, False)
    seen = set()
    frontier = []
    for f in f0:
        fin = fe in _closure(fn, {f}, True, False)
        frontier.append((f, _closure(pn, {ps}, True, fin), True))
    while frontier:
        nxt = []
        for f, pset, begin in frontier:
            key = (f, pset, begin)
            if key in seen:
                continue
            seen.add(key)
            fin = fe in _closure(fn, {f}, begin, False)
            pset = _closure(pn, pset, begin, fin)
            if pe in pset:
                return True
            for fm, f2 in fn.trans[f]:
                # vòng "chưa bắt đầu" của phía tool: luôn có thể bắt đầu lại ở ký tự sau
                for f2c in _closure(fn, {f2}, False, False):
                    fin2 = fe in _closure(fn, {f2c}, False, False)
                    p2 = set(_closure(pn, {ps}, False, fin2))
                    for p in pset:
                        for pm, pt in pn.trans[p]:
                            if pm & fm:
                                p2.add(pt)
                    nxt.append((f2c, _closure(pn, p2, False, fin2), False))
        frontier = nxt
    return False


# ==================================================================================================
# 2. Lệnh LOG trong mã OAI -> regex của chuỗi in ra
# ==================================================================================================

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
    import bisect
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

FIND_FUNCS = {"find": 1, "find_all": 1, "until_next": 1, "has_pattern": 1}
# Hằng đường dẫn mã OAI trong tool, dùng trong f-string "[SRC]".
PATH_CONSTS = ("RRC_C", "RRC_NGAP", "MAC_DL", "RA_C", "ULSCH_C", "GTP", "PDCP_API", "F1_CU_RRC", "F1_DU_RRC")
PLACEHOLDER = "(?:.+?)"


def _str_value(node, scope_assigns, module_consts):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(v.value)
            elif isinstance(v.value, ast.Name) and v.value.id in module_consts:
                parts.append(module_consts[v.value.id])
            else:
                parts.append(PLACEHOLDER)
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a = _str_value(node.left, scope_assigns, module_consts)
        b = _str_value(node.right, scope_assigns, module_consts)
        return a + b if a is not None and b is not None else None
    if isinstance(node, ast.Name) and node.id in scope_assigns:
        return _str_value(scope_assigns[node.id], {}, module_consts)
    return None


def extract_tool():
    src = TOOL.read_text()
    tree = ast.parse(src)
    consts = {n: getattr(ro, n) for n in PATH_CONSTS}
    patterns = []  # (pattern, nguồn, dòng trong tool, ref hoặc None, hàm tìm)
    unresolved = []
    xer = []       # (dòng, root, proc, kind, rrc_msg, ie_ids, tags)
    refs = []      # (ref, dòng trong tool)
    src_of = {"D": "DU", "DO": "DU", "C": "CUCP", "P": "CUUP"}   # D/DO: DU mới/cũ (du.log hoặc du2.log)

    for name in ("BR_VALIDATE",):
        for src_e, pat, kind, text, ref in getattr(ro, name):
            line = next(i + 1 for i, l in enumerate(src.splitlines()) if repr(pat)[1:-1] in l or pat in l)
            patterns.append((pat, src_e.name, line, ref, name))

    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        assigns = {}
        loops = {}  # biến vòng lặp -> [(giá trị, {tên biến khác: giá trị})] của "for a, b, c in ((...), ...)"
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                assigns.setdefault(n.targets[0].id, n.value)
            if isinstance(n, ast.For) and isinstance(n.target, ast.Tuple) and isinstance(n.iter, (ast.Tuple, ast.List)):
                names = [t.id if isinstance(t, ast.Name) else None for t in n.target.elts]
                rows = [e.elts for e in n.iter.elts if isinstance(e, ast.Tuple) and len(e.elts) == len(names)]
                for k, nm in enumerate(names):
                    if nm:
                        loops[nm] = [(row[k], {names[j]: row[j] for j in range(len(names)) if names[j]})
                                     for row in rows]
        cur_root = None
        calls = sorted((n for n in ast.walk(fn) if isinstance(n, ast.Call)), key=lambda n: (n.lineno, n.col_offset))
        for n in calls:
            fname = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", None)
            if fname in FIND_FUNCS:
                k = FIND_FUNCS[fname]
                if len(n.args) <= k:
                    continue
                srcname = None
                if k == 1 and isinstance(n.args[0], ast.Name):
                    srcname = src_of.get(n.args[0].id)
                arg = n.args[k]
                if isinstance(arg, ast.Name) and arg.id in loops:
                    for val, row in loops[arg.id]:
                        pv = _str_value(val, assigns, consts)
                        refv = _str_value(row["ref"], assigns, consts) if "ref" in row else None
                        if pv is None:
                            unresolved.append((n.lineno, ast.get_source_segment(src, val)))
                        else:
                            patterns.append((pv, srcname or "?", val.lineno, refv, fname))
                    continue
                pat = _str_value(arg, assigns, consts)
                if k == 1 and isinstance(n.args[0], ast.Name):
                    srcname = src_of.get(n.args[0].id)
                if pat is None:
                    if not (isinstance(n.args[k], ast.Name) and n.args[k].id == "pattern"):
                        unresolved.append((n.lineno, ast.get_source_segment(src, n.args[k])))
                    continue
                patterns.append((pat, srcname or "?", n.lineno, None, fname))
            elif fname == "find_xer":
                kw = {k.arg: k.value.value for k in n.keywords if isinstance(k.value, ast.Constant)}
                cur_root = kw.get("root", cur_root)
                xer.append((n.lineno, kw.get("root"), kw.get("proc"), kw.get("kind"), kw.get("rrc_msg")))
            elif fname == "ie_int" and n.args and isinstance(n.args[0], ast.Constant):
                xer.append((n.lineno, cur_root, None, None, ("IE", n.args[0].value)))
            elif fname in ("has", "flag_true") and n.args and isinstance(n.args[0], ast.Constant):
                xer.append((n.lineno, cur_root, None, None, ("TAG", n.args[0].value)))
    for i, l in enumerate(src.splitlines(), 1):
        for m in re.finditer(r'(openair\d/[\w/.-]+\.(?:c|cpp|h)|\{(' + "|".join(PATH_CONSTS) + r')\}):(\d+)', l):
            path = consts[m.group(2)] if m.group(2) else m.group(1)
            refs.append((f"{path}:{m.group(3)}", i))
    # bỏ trùng giữ thứ tự
    seen, uniq = set(), []
    for p in patterns:
        if (p[0], p[1]) not in seen:
            seen.add((p[0], p[1]))
            uniq.append(p)
    return uniq, unresolved, xer, refs


def top_alternatives(pattern: str):
    """Tách các nhánh '|' ở mức ngoài cùng (mỗi nhánh là một chuỗi log riêng)."""
    parsed = sre_parse.parse(pattern)
    if len(parsed.data) == 1 and parsed.data[0][0] is sre_c.BRANCH:
        alts = []
        depth, cur, i = 0, [], 0
        while i < len(pattern):
            ch = pattern[i]
            if ch == "\\":
                cur.append(pattern[i:i + 2])
                i += 2
                continue
            if ch == "[":
                j = i + 1
                while j < len(pattern) and pattern[j] != "]":
                    j += 2 if pattern[j] == "\\" else 1
                cur.append(pattern[i:j + 1])
                i = j + 1
                continue
            depth += ch == "("
            depth -= ch == ")"
            if ch == "|" and depth == 0:
                alts.append("".join(cur))
                cur = []
            else:
                cur.append(ch)
            i += 1
        alts.append("".join(cur))
        return alts
    return [pattern]


def required_words(pattern: str):
    """Từ (>=3 ký tự chữ/số/_) chắc chắn có trong mọi chuỗi khớp: chỉ lấy LITERAL ở dãy ngoài cùng."""
    runs, cur = [], []

    def walk(items):
        for op, av in items:
            if op is sre_c.LITERAL:
                cur.append(chr(av))
            elif op is sre_c.SUBPATTERN:
                walk(av[-1])
            elif op is sre_c.MAX_REPEAT and av[0] >= 1 and len(av[2]) == 1 and av[2][0][0] is sre_c.LITERAL:
                cur.append(chr(av[2][0][1]))
                runs.append("".join(cur))
                cur.clear()
            else:
                runs.append("".join(cur))
                cur.clear()
    walk(sre_parse.parse(pattern))
    runs.append("".join(cur))
    return [w for r in runs for w in re.findall(r'\w{3,}', r)]


# ==================================================================================================
# 4. Đối chiếu
# ==================================================================================================

class Checker:
    def __init__(self):
        self.oai = Oai(OAI)
        self.fmt_rx = [fmt_to_regex(s[4]) for s in self.oai.sites]
        self.word_index = defaultdict(set)
        for i, s in enumerate(self.oai.sites):
            for w in set(re.findall(r'\w{3,}', s[4])):
                self.word_index[w].add(i)
        self.str_sites = [i for i, s in enumerate(self.oai.sites) if "%s" in s[4] or ".*" in self.fmt_rx[i]]

    def sites_for(self, alt: str):
        """-> [(site, số từ cố định của mẫu có nguyên văn trong định dạng, tổng số từ)], tốt nhất trước.
        Ứng viên: lệnh có từ hiếm nhất của mẫu, cộng lệnh có %s và ít nhất một từ của mẫu (từ còn lại có thể do
        %s in ra)."""
        words = required_words(alt)
        known = [w for w in words if w in self.word_index]
        cands = set()
        if known:
            cands |= self.word_index[min(known, key=lambda w: len(self.word_index[w]))]
            str_sites = set(self.str_sites)
            for w in known:
                cands |= self.word_index[w] & str_sites
        else:
            cands = set(self.str_sites)
        out = []
        for i in cands:
            if self._safe(alt, i):
                lit = RE_SPEC.sub("\x00", self.oai.sites[i][4])
                out.append((i, sum(1 for w in words if w in lit), len(words)))
        out.sort(key=lambda x: (-x[1], not re.search(r'NR|nr_|gNB|5g|f1ap|e1ap|gtp', self.oai.sites[x[0]][0], re.I),
                                self.oai.sites[x[0]][0], self.oai.sites[x[0]][1]))
        return out

    def _safe(self, alt, i):
        try:
            return intersects(alt, self.fmt_rx[i])
        except (NotImplementedError, re.error, RecursionError):
            return False


def real_log_hits(patterns):
    """Mẫu -> {(func, dòng mã)} trong các run thật (kèm số dòng khớp)."""
    files = [("DU", "du.log"), ("DU", "du2.log"), ("CUCP", "cucp.log"), ("CUUP", "cuup.log")]
    out = {(p, s): defaultdict(int) for p, s, *_ in patterns}
    if not RUNS.is_dir():
        return out
    rx = {(p, s): re.compile(p.replace(PLACEHOLDER, ".+?")) for p, s, *_ in patterns}
    raw = {(p, s) for p, s, _, _, fname in patterns if fname in HEADER_FUNCS}
    for run in sorted(RUNS.iterdir()):
        if not (run / "cucp.log").exists():
            continue
        for sname, fname in files:
            path = run / fname
            if not path.exists():
                continue
            recs, _ = ro.parse_log_file(str(path), ro.Source[sname])
            keys = [k for k in rx if k[1] in (sname, "?")]
            for rec in recs:
                for k in keys:
                    if rx[k].search(rec.raw if k in raw else rec.msg):
                        out[k][(rec.func, rec.code_line)] += 1
    return out


def asn_index():
    def load(*globs):
        text = ""
        for g in globs:
            for p in sorted(OAI.glob(g)):
                text += p.read_text(errors="replace")
        return text
    return {
        "F1AP-PDU": load("openair2/F1AP/MESSAGES/ASN1/R16.21.0/*.asn"),
        # đúng bản grammar OAI build (các file *.cmake trong MESSAGES/)
        "E1AP-PDU": load("openair2/E1AP/MESSAGES/ASN.1/38463-g80.R16.78.0.asn"),
        "NGAP-PDU": load("openair3/NGAP/MESSAGES/ASN1/ngap-15.8.0.asn1"),
        "RRC": load("openair2/RRC/NR/MESSAGES/ASN.1/nr-rrc-17.3.0.asn1"),
    }


def check_xer(xer):
    asn = asn_index()
    rows = []
    for line, root, proc, kind, extra in xer:
        text = asn.get(root or "", "")
        if proc is not None:
            m = re.search(rf'^(id-[\w-]+)\s+ProcedureCode\s*::=\s*{proc}\b', text, re.M)
            rows.append((line, f"{root} procedureCode {proc} ({kind})", m.group(1) if m else None))
        if isinstance(extra, str):
            ok = re.search(rf'\b{re.escape(extra)}\b', asn["RRC"])
            rows.append((line, f"RRC c1 {extra}", extra if ok else None))
        elif isinstance(extra, tuple) and extra[0] == "IE":
            m = re.search(rf'^(id-[\w-]+)\s+ProtocolIE-ID\s*::=\s*{extra[1]}\b', text, re.M)
            rows.append((line, f"{root} IE id {extra[1]}", m.group(1) if m else None))
        elif isinstance(extra, tuple) and extra[0] == "TAG":
            ok = re.search(rf'\b{re.escape(extra[1])}\b', text)
            rows.append((line, f"{root} trường <{extra[1]}>", extra[1] if ok else None))
    return rows


def check_refs(refs, checker, matched_sites):
    rows = []
    for ref, line in refs:
        path, ln = ref.rsplit(":", 1)
        ln = int(ln)
        p = OAI / path
        if not p.exists():
            rows.append((line, ref, "file không tồn tại", False))
            continue
        lines = p.read_text(errors="replace").splitlines()
        if ln > len(lines):
            rows.append((line, ref, "dòng vượt quá độ dài file", False))
            continue
        site = next((i for i, s in enumerate(checker.oai.sites) if s[0] == path and s[1] <= ln <= s[2]), None)
        if site is not None:
            used = site in matched_sites
            rows.append((line, ref, ("lệnh log tool có tìm: " if used else "lệnh log (tool không tìm chuỗi này): ")
                         + checker.oai.sites[site][4].strip()[:70], True))
        else:
            rows.append((line, ref, "dòng mã: " + lines[ln - 1].strip()[:70], True))
    return rows


# Mẫu chỉ khớp nhờ %s và chưa thấy trong log thật, đã xem tay với mã OAI (mẫu -> lệnh LOG và lý do).
REVIEWED = {
    "cannot re-establish SRB 1": "nr_pdcp_oai_api.c:963 'UE %4.4lx cannot re-establish %sRB %d, RB not found', %s = \"S\"",
    "cannot re-establish SRB 2": "nr_pdcp_oai_api.c:963, %s = \"S\"",
    r"cannot re-establish DRB (\d+)": "nr_pdcp_oai_api.c:963, %s = \"D\"",
}

_CACHE = {}


def run_all():
    if "r" in _CACHE:
        return _CACHE["r"]
    patterns, unresolved, xer, refs = extract_tool()
    ck = Checker()
    results = []  # (pattern, alt, nguồn, dòng tool, ref, hàm, [site idx])
    matched = set()
    for pat, sname, line, ref, fname in patterns:
        for alt in top_alternatives(pat):
            sites = [] if fname in HEADER_FUNCS else ck.sites_for(alt)
            matched.update(i for i, _, _ in sites)
            results.append((pat, alt, sname, line, ref, fname, sites))
    hits = real_log_hits(patterns)
    r = dict(patterns=patterns, unresolved=unresolved, xer=check_xer(xer), refs=check_refs(refs, ck, matched),
             results=results, hits=hits, ck=ck)
    _CACHE["r"] = r
    return r


def classify(r, res):
    """-> (trạng thái, ghi chú).
    OK_LOG     đã thấy trong log thật và dòng mã OAI in ra nằm trong một lệnh LOG khớp mẫu (bằng chứng mạnh nhất)
    OK_EXACT   chưa thấy trong log thật; có lệnh LOG chứa nguyên văn mọi từ cố định của mẫu
    REVIEW     chưa thấy trong log thật; chỉ khớp nhờ phần %s của định dạng: cần xem tay
    NO_SOURCE  không lệnh LOG nào in được chuỗi khớp: mẫu sai
    BAD_REF    [SRC] của bảng nhánh không trỏ vào lệnh LOG khớp mẫu
    LOG_MISMATCH  log thật khớp mẫu nhưng đến từ dòng mã không phải lệnh LOG khớp mẫu
    HEADER_LOG: tiêu đề dòng log, chỉ kiểm được bằng log thật"""
    pat, alt, sname, line, ref, fname, sites = res
    ck = r["ck"]
    alt_rx = re.compile(alt.replace(PLACEHOLDER, ".+?"))
    h = {k: n for k, n in r["hits"][(pat, sname)].items()}
    if fname in HEADER_FUNCS:
        return ("HEADER_LOG" if h else "NO_SOURCE"), "tiêu đề dòng log OAI ([MOD] mức), kiểm bằng log thật"
    if not sites:
        return "NO_SOURCE", "không lệnh LOG nào trong mã OAI in được chuỗi khớp"
    idx = [i for i, _, _ in sites]
    if ref:
        rp, rl = ref.rsplit(":", 1)
        if not any(ck.oai.sites[i][0] == rp and ck.oai.sites[i][1] <= int(rl) <= ck.oai.sites[i][2] for i in idx):
            best = ck.oai.sites[idx[0]]
            return "BAD_REF", f"[SRC] {ref} không phải lệnh log khớp mẫu (OAI in: {best[4].strip()[:60]!r})"
    if h:
        spans = [(ck.oai.sites[i][1], ck.oai.sites[i][2]) for i in idx]
        bad = sorted({cl for (fn, cl) in h if cl is not None and not any(a <= cl <= b for a, b in spans)})
        # mẫu nhiều nhánh: dòng log thật có thể thuộc nhánh khác, chỉ tính ở mẫu một nhánh
        if bad and len(top_alternatives(pat)) == 1:
            return "LOG_MISMATCH", f"log thật có dòng mã {bad[:3]} ngoài các lệnh LOG khớp"
        return "OK_LOG", ""
    i, nlit, nw = sites[0]
    if nlit == nw:
        return "OK_EXACT", ""
    return "REVIEW", f"chỉ {nlit}/{nw} từ cố định có nguyên văn; phần còn lại do %s in ra"


def summary(r):
    out = defaultdict(list)
    for res in r["results"]:
        st, note = classify(r, res)
        out[st].append((res, note))
    return out


# ==================================================================================================
# 5. Test
# ==================================================================================================

@unittest.skipUnless((OAI / "openair2").is_dir(), "chưa có checkout OAI ở lab/upstream/openairinterface5g")
class TestOaiSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_all()
        cls.s = summary(cls.r)

    def test_every_pattern_resolved(self):
        self.assertEqual(self.r["unresolved"], [], "mẫu tìm không trích được từ AST")

    def test_every_log_pattern_exists_in_oai(self):
        bad = [(res[3], res[1]) for res, _ in self.s.get("NO_SOURCE", [])]
        self.assertEqual(bad, [], "mẫu không khớp lệnh LOG nào trong mã OAI (dòng tool, mẫu)")

    def test_no_unreviewed_partial_match(self):
        bad = [(res[3], res[1]) for res, _ in self.s.get("REVIEW", []) if res[1] not in REVIEWED]
        self.assertEqual(bad, [], "mẫu chỉ khớp nhờ %s, chưa thấy trong log thật: xem tay rồi thêm vào REVIEWED")

    def test_branch_refs_point_to_matching_log(self):
        bad = [(res[3], note) for res, note in self.s.get("BAD_REF", [])]
        self.assertEqual(bad, [])

    def test_real_log_lines_come_from_matching_log_call(self):
        bad = [(res[3], res[1], note) for res, note in self.s.get("LOG_MISMATCH", [])]
        self.assertEqual(bad, [])

    def test_all_src_refs_exist(self):
        bad = [row for row in self.r["refs"] if not row[3]]
        self.assertEqual(bad, [])

    def test_xer_codes_and_fields_exist_in_asn1(self):
        bad = [row[:2] for row in self.r["xer"] if row[2] is None]
        self.assertEqual(bad, [])


def report():
    r = run_all()
    s = summary(r)
    ck = r["ck"]
    print(f"OAI: {OAI} ({len(ck.oai.sites)} lệnh log, {len(ck.oai.wrappers)} macro bọc)")
    print(f"Tool: {len(r['patterns'])} mẫu tìm, {len(r['results'])} nhánh chuỗi log; "
          f"{len(r['refs'])} vị trí [SRC]; {len(r['xer'])} kiểm XER\n")
    order = ["NO_SOURCE", "BAD_REF", "LOG_MISMATCH", "REVIEW", "OK_EXACT", "HEADER_LOG", "OK_LOG"]
    for st in order:
        print(f"{st}: {len(s.get(st, []))}")
    for st in order:
        items = s.get(st, [])
        if not items:
            continue
        print(f"\n== {st}")
        for res, note in items:
            pat, alt, sname, line, ref, fname, sites = res
            h = r["hits"][(pat, sname)]
            where = ", ".join(f"{ck.oai.sites[i][0].split('/')[-1]}:{ck.oai.sites[i][1]}" for i, _, _ in sites[:2])
            more = f" (+{len(sites) - 2})" if len(sites) > 2 else ""
            print(f"  tool:{line:<5} {sname:<5} {alt[:70]!r}")
            print(f"        OAI: {where}{more}  log thật: {sum(h.values())} dòng  {note}")
            if st in ("REVIEW", "OK_EXACT", "BAD_REF") and sites:
                print(f"        OAI in: {ck.oai.sites[sites[0][0]][4].strip()[:110]!r}")
    print("\n== [SRC]")
    for line, ref, text, ok in r["refs"]:
        print(f"  tool:{line:<5} {'OK ' if ok else 'SAI'} {ref:<55} {text}")
    print("\n== XER")
    for line, what, name in r["xer"]:
        print(f"  tool:{line:<5} {'OK ' if name else 'SAI'} {what:<50} {name or ''}")
    if r["unresolved"]:
        print("\n== Không trích được:", r["unresolved"])


if __name__ == "__main__":
    if "--report" in sys.argv:
        report()
    else:
        unittest.main()
