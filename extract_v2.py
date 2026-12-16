# extract_v2.py
import json
import re
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

DROP_TAGS = {"script", "style", "link", "meta", "nav", "footer", "form", "iframe",
             "svg", "canvas", "button", "select", "option", "input", "textarea",
             "template", "object", "embed", "video", "audio", "map", "area"}
HEAD_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
PARA_TAGS = {"p", "blockquote", "pre", "figcaption", "li", "dd", "dt", "summary"}
BLOCK_KINDS = PARA_TAGS | {"table_row", "text"} | HEAD_TAGS

NOISE_ATTR = re.compile(
    r"(?:^|[-_ ])(?:nav|navi|menu|footer|foot|header|top-?bar|sidebar|side|crumb|breadcrumb|"
    r"comment|share|social|subscribe|newsletter|copyright|advert|advertisement|ads?|gg|"
    r"banner|promo|related|recommend|hot|rank|pagination|pager|toolbar|login|qrcode|"
    r"download|float|popup)(?:$|[-_ ])", re.I)
PUNCT = set("，。！？；：、（）《》“”‘’—…·,.!?;:()[]{}\"'")
BOILER_PREFIX = re.compile(
    r"^(?:分享|收藏|点赞|在看|阅读原文|责任编辑|责编|校对|来源|原标题|版权|免责|"
    r"上一篇|下一篇|相关阅读|推荐阅读|延伸阅读|热门推荐|猜你喜欢|扫码|长按|关注|"
    r"Copyright|©|All Rights Reserved|\d{4}[-/年]\d{1,2}[-/月]\d{1,2})", re.I)


# ---------- 1. 编码判定 ----------
def decode_html(raw, content_type=""):
    """Content-Type charset -> <meta charset> -> utf-8 -> gb18030 -> big5 -> 容错。
    不依赖 requests 的 r.encoding：无 charset 时它给 ISO-8859-1，中文必乱。"""
    if isinstance(raw, str):
        return raw
    raw = bytes(raw)
    cands = []
    m = re.search(r"charset\s*=\s*[\"']?([\w\-]+)", content_type or "", re.I)
    if m:
        cands.append(m.group(1))
    m = re.search(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w\-]+)", raw[:4096], re.I)
    if m:
        cands.append(m.group(1).decode("ascii", "ignore"))
    cands += ["utf-8", "gb18030", "big5"]
    seen = set()
    for enc in cands:
        enc = (enc or "").strip().lower()
        if enc in ("gb2312", "gbk"):
            enc = "gb18030"
        if not enc or enc in seen:
            continue
        seen.add(enc)
        try:
            text = raw.decode(enc, "strict")
        except (LookupError, UnicodeDecodeError):
            continue
        if text.count("\ufffd") <= len(text) * 0.002:
            return text
    return raw.decode("utf-8", "replace")


# ---------- 2. 脚本内嵌 JSON 抢正文 ----------
def _walk_json(obj, depth=0):
    if depth > 12:
        return
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk_json(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_json(v, depth + 1)


def _text_to_paras(text, min_len=20):
    parts = re.split(r"\r?\n+", text or "")
    out = []
    for p in parts:
        p = re.sub(r"\s+", " ", p).strip()
        if len(p) >= min_len:
            out.append(p)
    return out


def _jsonld_paragraphs(soup):
    out = []
    for s in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(s.string or s.get_text() or "")
        except Exception:
            continue
        for obj in _walk_json(data):
            if not isinstance(obj, dict):
                continue
            for key in ("articleBody", "text", "description"):
                body = obj.get(key)
                if isinstance(body, str) and len(body) >= 200:
                    out += _text_to_paras(body)
                    break
    return out


def _state_json_paragraphs(soup):
    """__NEXT_DATA__ / __INITIAL_STATE__ / __NUXT__ 等内嵌状态里的正文。"""
    out = []
    keys = ("__NEXT_DATA__", "__INITIAL_STATE__", "__NUXT__", "__PRELOADED_STATE__")
    for s in soup.find_all("script"):
        raw = s.string or s.get_text() or ""
        if not raw or not any(k in raw for k in keys):
            continue
        i, j = raw.find("{"), raw.rfind("}")
        if i < 0 or j <= i:
            continue
        try:
            data = json.loads(raw[i:j + 1])
        except Exception:
            continue
        for obj in _walk_json(data):
            if not isinstance(obj, dict):
                continue
            for key in ("articleBody", "content", "body", "html", "text"):
                v = obj.get(key)
                if isinstance(v, str) and len(v) >= 300:
                    plain = re.sub(r"<[^>]+>", "\n", v)
                    out += _text_to_paras(plain)
                    break
    return out


# ---------- 3. 预清洗 ----------
def _looks_noise(el):
    attrs = " ".join([el.get("id") or "", " ".join(el.get("class") or [])]).strip()
    return bool(attrs and NOISE_ATTR.search(attrs))


def _preclean(soup):
    # noscript 还原（懒加载站点正文/图片常在此）
    for ns in soup.find_all("noscript"):
        frag = ns.decode_contents()
        if re.search(r"<(?:img|p|div|article|section|table)\b", frag, re.I):
            ns.replace_with(BeautifulSoup(frag, "html.parser"))
        else:
            ns.decompose()
    # 删 script 前先抢内嵌正文
    extra_paras = _jsonld_paragraphs(soup) + _state_json_paragraphs(soup)
    for tag in soup.find_all(["script", "style", "link", "meta", "template"]):
        tag.decompose()
    for name in ("nav", "footer", "form", "iframe", "svg", "button",
                 "select", "textarea", "aside", "object", "embed"):
        for tag in soup.find_all(name):
            tag.decompose()
    # 属性噪声：含标题的子容器豁免
    for tag in soup.find_all(["div", "section", "ul", "ol", "header"]):
        if not _looks_noise(tag):
            continue
        if tag.find(HEAD_TAGS):
            continue
        tag.decompose()
    # 懒加载图片地址修正（导出用，不影响正文）
    for img in soup.find_all("img"):
        src = img.get("src") or ""
        if not src or src.startswith("data:"):
            for k in ("data-src", "data-original", "data-lazy-src",
                      "data-actualsrc", "data-echo", "data-original-src"):
                if img.get(k):
                    img["src"] = img[k]
                    break
    return soup, extra_paras


# ---------- 4. 文本密度 / 链接密度 / 标点密度打分 ----------
def _title_grams(title):
    t = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", title or "")
    return {t[i:i + 2] for i in range(len(t) - 1)} if len(t) >= 2 else set()


def _stats(el):
    text = el.get_text(" ", strip=True)
    n = len(text)
    if n == 0:
        return 0, 1.0, 0.0, 1
    link_chars = sum(len(a.get_text(" ", strip=True)) for a in el.find_all("a"))
    punct = sum(1 for ch in text if ch in PUNCT)
    tags = sum(1 for _ in el.find_all(True))
    return n, link_chars / n, punct / n, max(tags, 1)


def _container_score(el, title_grams, depth=0):
    n, link_ratio, punct_ratio, tags = _stats(el)
    if n < 80:
        return -1.0
    if link_ratio > 0.5:                       # 链接墙
        return -1.0
    density = n / tags                         # 每标签承载字数
    score = density * (1.0 - link_ratio) * (0.6 + min(punct_ratio * 6, 1.4))
    if title_grams:
        text = el.get_text(" ", strip=True)
        hit = sum(1 for g in title_grams if g in text)
        score *= 1.0 + min(hit, 8) * 0.05      # 标题只做 5% 级微调
    if el.name in ("body", "html"):
        score *= 0.4                           # 全页必含噪声，压低
    score *= 1.0 + min(depth, 20) * 0.01       # 同分时偏深（更纯）
    return score


def _pick_container(soup, title_grams):
    cands = []
    for sel in ("article", "main", "[role=main]",
                "[itemprop=articleBody]", "[itemprop=text]"):
        cands += soup.select(sel)
    cands += soup.find_all(["div", "section", "td"])
    if soup.body:
        cands.append(soup.body)
    best, best_score, seen = None, 0.0, set()
    for el in cands:
        if id(el) in seen:
            continue
        seen.add(id(el))
        depth = sum(1 for _ in el.parents)
        sc = _container_score(el, title_grams, depth)
        if sc > best_score:
            best, best_score = el, sc
    return best or soup.body or soup


# ---------- 5. 块级顺序抽取（保留标题层级）----------
def _blocks(root):
    out = []

    def walk(node):
        for child in list(node.children):
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                t = re.sub(r"\s+", " ", str(child)).strip()
                if t:
                    out.append(("text", t))
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name.lower()
            if name in DROP_TAGS:
                continue
            if name == "br":
                out.append(("br", ""))
                continue
            if name == "table":
                for tr in child.find_all("tr"):
                    cells = [c.get_text(" ", strip=True)
                             for c in tr.find_all(["td", "th"], recursive=False)]
                    cells = [c for c in cells if c]
                    if len(cells) >= 2:
                        out.append(("table_row", " | ".join(cells)))
                    elif cells:
                        out.append(("table_row", cells[0]))
                continue
            if name in HEAD_TAGS:
                t = child.get_text(" ", strip=True)
                if t:
                    out.append((name, t))
                continue
            if name in PARA_TAGS:
                t = child.get_text(" ", strip=True)
                if t:
                    out.append((name, t))
                continue
            walk(child)                        # 透明容器继续下钻

    walk(root)
    return out


def _merge_blocks(blocks, min_len=12):
    merged, buf = [], []

    def flush():
        if not buf:
            return
        text = ""
        for frag in buf:
            if not text:
                text = frag
            elif text[-1].isascii() and text[-1].isalnum() \
                    and frag[0].isascii() and frag[0].isalnum():
                text += " " + frag
            else:
                text += frag
        text = re.sub(r"[ \t\u3000]+", " ", text).strip()
        if text:
            merged.append(("text", text))
        buf.clear()

    for kind, text in blocks:
        if kind == "br":
            flush()
        elif kind in BLOCK_KINDS and kind != "text":
            flush()
            if len(text) >= 2:
                merged.append((kind, text))
        else:
            if text:
                buf.append(text)
    flush()

    out = []
    for kind, text in merged:
        if kind == "text" and len(text) < min_len and out \
                and out[-1][0] in ("text", "p", "li", "blockquote"):
            pk, pt = out[-1]
            sep = " " if pt[-1:].isascii() and text[:1].isascii() else ""
            out[-1] = (pk, pt + sep + text)
        else:
            out.append((kind, text))
    return out


# ---------- 6. 对外入口 ----------
def extract_v2(html_text, title="", min_para=12):
    """返回 [(kind, text), ...]，kind ∈ h1..h6 / p / li / table_row / text。"""
    soup = BeautifulSoup(html_text, "html.parser")
    soup, extra_paras = _preclean(soup)
    grams = _title_grams(title)
    container = _pick_container(soup, grams)
    blocks = _merge_blocks(_blocks(container), min_len=min_para)
    chars = sum(len(t) for k, t in blocks if k != "h1")

    if chars < 200:                            # 容器失手 → 全页兜底
        alt = _merge_blocks(_blocks(soup.body or soup), min_len=min_para)
        if sum(len(t) for k, t in alt) > chars:
            blocks, chars = alt, sum(len(t) for k, t in alt)

    if extra_paras and chars < 300:            # 内嵌 JSON 兜底
        blocks += [("text", p) for p in extra_paras]

    return [(k, t) for k, t in blocks
            if not (k == "text" and len(t) <= 120 and BOILER_PREFIX.search(t))]


def blocks_to_paras(blocks, keep_heads=False):
    kinds = {"text", "p", "blockquote", "pre", "figcaption",
             "li", "dd", "dt", "summary", "table_row"}
    if keep_heads:
        kinds |= HEAD_TAGS
    return [t for k, t in blocks if k in kinds and t]
