# -*- coding: utf-8 -*-
"""小满的歌 · AstrBot 点歌插件：点歌指令解析（与 DSH「小满的 QQ」的 cover/commands.js 逐条对齐）。

纯 Python 标准库，不依赖 AstrBot；main.py 与 selftest.py 都从这里引用。
来源：dsh-xiaoman-qq/cover/commands.js（重写自 dsh-xiaoman-cover-qq 0.4.5 的 commands.ts）。
"""
import re

_CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

_LEAD = re.compile(r"^(?:帮我|给我|我想听|想听|我要听|要听|点一首|点一个|点个|点|来一首|来一个|来|听听|听|翻唱|唱|一首|首|一曲|曲|一个|个|一下|下|的|，|,|:|：|\s)+")
_TAIL = re.compile(r"[\s\u3000，,。.!！?？~～…、:：;；_)）」』”\"'\]]+$")
_TAIL_WORD = re.compile(r"(?:吧|呀|啊|嘛|呢|哦|噢|喔|哈|啦|呗|咯|咧|哟|哒|呐|嘞)+$")
_WRAP = re.compile(r"^[《「『“\"'\[]+|[》」』”\"'\]]+$")
_NOT_NAME = re.compile(r"^(?:得(?:真|好|不|太|很|挺|蛮)|的(?:真|好|不|太|很|挺|蛮)|完了?$|了$|好几|几(?:首|个|遍|次|句)|每(?:首|个)|这(?:首|个|些)|那(?:首|个|些)|首歌|啊|吧|呀|嘛|呢|哦|噢|喔|啥)")
_LEAD_CHAT = re.compile(r"^(?:那|就|再|嗯|呃|好|行)\s*(?=(?:(?:那|就|再|嗯|呃|好|行)\s*)*(?:点|唱|来|要|想|给我|帮我|翻唱|听|一首|一曲))")
_WANT_PATTERNS = [
    re.compile(r"^(?:我|俺)?(?:要|想|好想|特别想|超想|非常想)?(?:听)?(?:你|小满)?(?:给|帮|替)?(?:我)?(?:唱|翻唱)(?:一首|一曲|一个|个)?\s*(.+)$"),
    re.compile(r"^(?:我|俺)?(?:要|想)?(?:点|来|要)(?:一首|一曲|一个|个)\s*(.+)$"),
    re.compile(r"^点歌(?:一首|一曲|一个|个)?\s*(.+)$"),
]
_LEAD_PLAY = re.compile(r"^放(?:歌)?\s+(?:一首\s+|一个\s+)?(.{1,40})$")
_LEAD_PLAY2 = re.compile(r"^放(?:一首|一个)\s*(.{1,40})$")


def _strip_tail(raw: str) -> str:
    out = raw
    for _ in range(5):
        before = out
        out = _TAIL_WORD.sub("", out)
        out = _TAIL.sub("", out).strip()
        if out == before:
            break
    return out


def _strip_wrap(s: str) -> str:
    return _WRAP.sub("", s).strip()


def clean_name(raw: str, prefixes) -> str:
    """「唱 慢慢喜欢你 吧」→「慢慢喜欢你」：去前缀、尾部语气词与标点、书名号，折空白。"""
    t = raw.replace("\u3000", " ").strip()
    if t.startswith("/"):
        t = t[1:].strip()
    for p in prefixes:
        if p and t.startswith(p):
            t = t[len(p):]
            break
    t = _LEAD.sub("", _strip_tail(t))
    t = _strip_wrap(_strip_tail(t))
    return re.sub(r"\s+", " ", t).strip()


def parse_play(text: str):
    """「放 02 逆光」「放一首 02 逆光」= 放歌库里已经下载过的原曲；不是这种说法就 None。"""
    t = text.replace("\u3000", " ").strip()
    body = t[1:].strip() if t.startswith("/") else t
    m = _LEAD_PLAY.match(body) or _LEAD_PLAY2.match(body)
    if not m:
        return None
    name = _strip_wrap(_strip_tail(m.group(1))).strip()
    return name or None


def parse_command(text: str, prefixes):
    """从一句话里认出想听什么歌；不是点歌就 None（必须以前缀开头，避免把闲聊当点歌）。"""
    t = text.replace("\u3000", " ").strip()
    if not t:
        return None
    body = t[1:].strip() if t.startswith("/") else t
    body = re.sub(r"^唱首歌\s*", "唱 ", body)
    for _ in range(2):
        if any(p and body.startswith(p) for p in prefixes):
            break
        nxt = _LEAD_CHAT.sub("", body, count=1)
        if nxt == body:
            break
        body = nxt
    has_prefix = any(p and body.startswith(p) for p in prefixes)
    sang = re.match(r"^(.{2,12}?)(?:唱的那首|唱的)\s*(.{1,30})$", body)
    if not has_prefix:
        if not sang:
            return None
        who = sang.group(1).strip()
        title = _strip_wrap(_strip_tail(sang.group(2))).strip()
        if not title or re.match(r"^(?:你|我|他|她|它|小满)", who) or re.match(r"^(?:真|好|太|很|不|得|挺|还)", title):
            return None
        return who + "-" + title
    raw = clean_name(body, prefixes)
    name = re.sub(r"^(?:你|小满|你给我|你给|帮我|给我|替)?(?:唱|翻唱)(?:的|一首|一曲|一个|个)?\s*", "", raw)
    if body.startswith("唱") and name.startswith("歌"):
        return None
    if _NOT_NAME.match(name):
        return None
    if 2 <= len(name) <= 60:
        return name
    return None


def natural_song(text: str):
    """不用「唱」开头也能点歌：只认「我要听你唱 X / 来一首 X / 点歌 X」这几种，判不准就 None。"""
    t = text.replace("\u3000", " ").strip()
    if not t or len(t) > 80:
        return None
    t = _LEAD_CHAT.sub("", t, count=1)
    for rx in _WANT_PATTERNS:
        m = rx.match(t)
        if not m:
            continue
        name = _strip_wrap(_strip_tail(m.group(1)))
        name = _strip_tail(_LEAD.sub("", _strip_tail(name)))
        name = _strip_tail(name)
        if len(name) < 2 or len(name) > 60:
            continue
        if name.startswith("歌"):
            continue
        if _NOT_NAME.match(name):
            continue
        return name
    return None


def wants_song(text: str) -> bool:
    """像是在问「想听歌」但没认出歌名：用来给一句引导。"""
    t = text.replace("\u3000", " ").strip()
    if not t or len(t) > 80:
        return False
    return bool(re.search(r"(?:想听|要听|听你唱|给我唱|替你唱|来一首|点一首|点歌|唱一首|唱个|翻唱)", t))


def flat(s) -> str:
    return re.sub(r"\s", "", str(s or "")).lower()


def similar(query: str, title: str) -> bool:
    """标题里至少要有歌名里连续两个字，才算搜到的是同一首。"""
    q = re.sub(r"\s", "", query or "")
    t = re.sub(r"\s", "", title or "")
    if len(q) < 2:
        return True
    return any(q[i:i + 2] in t for i in range(len(q) - 1))


def fmt(sec) -> str:
    try:
        sec = float(sec)
    except Exception:
        return "?"
    if not (sec > 0):
        return "?"
    m = int(sec // 60)
    s = int(round(sec % 60))
    if s == 60:
        m += 1
        s = 0
    return "%d:%02d" % (m, s)


def pick_index(text: str, count: int):
    """'2' / '第2个' / '第二个' → 2；'0' / '算了' / '取消' → 0；不是选择 → None。"""
    t = re.sub(r"\s", "", text or "").strip()
    t = re.sub(r"[。.!！?？~～]", "", t)
    if not t:
        return None
    if t in ("0", "算了", "都不", "都不要", "取消"):
        return 0
    m = re.match(r"^(?:第)?([0-9]+)(?:个|首|条)?$", t)
    if m:
        n = int(m.group(1))
        return n if 0 <= n <= count else None
    m2 = re.match(r"^(?:第)?([一二三四五六七八九十])(?:个|首|条)?$", t)
    if m2:
        n = _CN[m2.group(1)]
        return n if 1 <= n <= count else None
    return None


def looks_pick(raw: str) -> bool:
    """待选期间这句像不像在挑版本（不是随便闲聊）。"""
    t = re.sub(r"\s", "", raw or "")
    if not t:
        return False
    if re.search(r"[0-9一二三四五六七八九十]", t) and len(t) <= 12:
        return True
    return bool(re.search(r"原唱|原版|纯享|无损|那版|这个|这首|第|应该|翻唱|选|哪个|要买|要林", t))


def _hit_up(h) -> str:
    return str((h.get("up") if h.get("up") is not None else h.get("author")) or "")


def _hit_dur(h) -> float:
    try:
        return float(h.get("durationSec") if h.get("durationSec") is not None else (h.get("duration") or 0))
    except Exception:
        return 0.0


def match_hit(text: str, hits):
    """一句话挑候选：先认纯序号，再按作者/标题的词命中；命中不了 → None（让调用方提示重选）。"""
    n = pick_index(text, len(hits))
    if n is not None:
        return n
    raw = re.sub(r"\s", "", text or "")
    raw = re.sub(r"[。.!！?？~～]", "", raw)
    if not raw:
        return None
    want_original = bool(re.search(r"原唱|原版|纯享|无损", raw))
    best, best_score = -1, 0
    for i, h in enumerate(hits):
        title = re.sub(r"\s", "", str(h.get("title") or ""))
        author = re.sub(r"\s", "", _hit_up(h))
        score = 0
        if len(author) >= 2 and author in raw:
            score += 6
        else:
            for k in range(0, len(author) - 1):
                w = author[k:k + 2]
                if re.match(r"^[0-9\W]+$", w):
                    continue
                if w in raw:
                    score += 2
        for k in range(0, len(title) - 1):
            w = title[k:k + 2]
            if re.match(r"^[0-9\W]+$", w):
                continue
            if w in raw:
                score += 1
        if want_original and re.search(r"原唱|原版|纯享|无损", title):
            score += 2
        if score > best_score:
            best_score, best = score, i
    if best >= 0 and best_score >= 3:
        return best + 1
    return None


def hit_line(i: int, h) -> str:
    """候选列表一行：'1. 标题（UP · 4:15）'"""
    dur = _hit_dur(h)
    return "%d. %s（%s%s）" % (i + 1, str(h.get("title") or ""), _hit_up(h), (" · " + fmt(dur)) if dur else "")
