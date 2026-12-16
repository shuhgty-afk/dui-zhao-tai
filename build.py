#!/usr/bin/env python3
"""对照台静态文字版导出器（只读 app.db，不联网、不推送）。

数据源:
  - board_snapshots 最新一条 payload.events（看板冻结快照事件）
  - article_cache（正文缓存；库里没有 articles 表，正文在此表 paragraphs 字段）
产物（本目录）:
  - data.json   全量导出：events（带匹配到的缓存正文）+ articles（article_cache 全表）
  - index.html  列表页：只内嵌列表字段（不带正文，轻量防闪退），分页渲染，
                点标题跳 article/<id>.html 新网页直接正文
  - article/<id>.html  每条独立页：直接正文开始，无装饰无说明，
                带返回列表/字体调节/已看完（与列表共用 localStorage）
用法: python3 build.py [app.db 路径]
"""
import hashlib
import html as html_mod
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlparse, parse_qsl, urlencode

HERE = Path(__file__).resolve().parent
DB = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
    "~/workspace/ts-spaces/mei-ri-xin-wen-kan-ban/app.db").expanduser()

# 与 server/src/actions.ts 的 normLink 同口径：去跟踪参数/锚点/AMP/末尾斜杠，参数排序
TRACKING = re.compile(
    r"^(utm_|fbclid|gclid|dclid|mc_|ref$|source$|spm$|from$|share$|_ga$|"
    r"output$|amp$|fb_action|igshid|msclkid|yclid|_hsenc|_hsmi|vero_|wickedid)", re.I)


def norm_link(raw: str) -> str:
    raw = (raw or "").strip()
    try:
        u = urlparse(raw)
        if not u.scheme or not u.netloc:
            raise ValueError
        path = re.sub(r"/amp/?$", "", u.path, flags=re.I)
        path = re.sub(r"/index\.html?$", "", path, flags=re.I)
        path = path.rstrip("/") or "/"
        params = sorted((k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
                        if not TRACKING.search(k))
        q = urlencode(params)
        return f"{u.scheme}://{u.netloc.lower()}{path}" + (f"?{q}" if q else "")
    except Exception:
        return raw.lower()


def parse_paras(v):
    if not v:
        return []
    try:
        out = json.loads(v)
        if isinstance(out, list):
            return [str(x) for x in out if str(x).strip()]
    except Exception:
        pass
    return [v] if str(v).strip() else []


sys.path.insert(0, str(HERE))
from quality import assess, clean_paras, valid_paras  # noqa: E402 共享质量门


def main():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)  # 只读，绝不写原库
    con.row_factory = sqlite3.Row
    snap = con.execute(
        "SELECT id, generated_at_beijing, payload FROM board_snapshots ORDER BY id DESC LIMIT 1"
    ).fetchone()
    board = json.loads(snap["payload"])
    events = [e for e in board.get("events", []) if e.get("review_status") != "pending"]

    articles = []
    by_norm, by_url = {}, {}
    for r in con.execute("SELECT * FROM article_cache ORDER BY id"):
        a = {
            "id": r["id"], "url": r["url"], "norm_link": r["norm_link"],
            "source": r["source"], "title": r["title"], "title_zh": r["title_zh"],
            "status": r["status"], "channel": r["channel"],
            "archive_url": r["archive_url"],
            "paragraphs": parse_paras(r["paragraphs"]),
            "paragraphs_zh": parse_paras(r["paragraphs_zh"]),
            "summary": r["summary"], "summary_zh": r["summary_zh"],
        }
        articles.append(a)
        if a["norm_link"]:
            by_norm.setdefault(a["norm_link"], a)
        if a["url"]:
            by_url.setdefault(a["url"], a)
    con.close()

    def match(link):
        return by_norm.get(norm_link(link)) or by_url.get(link)

    # 全文缓冲补抓叠加（buffer_refill.py 产物；默认缓冲前100，见该脚本）
    deleted_path = HERE / "deleted_ledger.json"
    deleted_ledger = set(json.loads(deleted_path.read_text(encoding="utf-8"))
                         if deleted_path.exists() else [])
    read_ledger_path = HERE / "read_ledger.json"
    read_ledger = set(json.loads(read_ledger_path.read_text(encoding="utf-8"))
                      if read_ledger_path.exists() else [])
    extra_path = HERE / "extra_bodies.json"
    extra = json.loads(extra_path.read_text(encoding="utf-8")) if extra_path.exists() else {}

    out_events, with_body = [], 0
    for e in events:
        _t0 = e.get("title_zh") or e.get("title", "")
        _u0 = e["links"][0].get("link", "") if e.get("links") else ""
        if f"{_t0}|{_u0}" in deleted_ledger:
            continue  # 已看完永久删除: 看板与静态都不再出现
        cands = []
        links = []
        for l in e.get("links", []):
            a = match(l.get("link", ""))
            links.append({**l, "cached_body": bool(a and a["paragraphs"])})
            if a and a["paragraphs"] and a["status"] in ("ok", "partial"):
                cands.append(a)
        body = None
        if cands:  # ok 优先，其次正文最长
            best = max(cands, key=lambda a: (a["status"] == "ok",
                                             sum(len(p) for p in a["paragraphs"])))
            body = {
                "article_id": best["id"], "source": best["source"],
                "title": best["title"], "url": best["url"], "status": best["status"],
                "paragraphs": best["paragraphs"],
                "paragraphs_zh": best["paragraphs_zh"],
            }
        title_e = e.get("title_zh") or e.get("title", "")
        if body and not valid_paras(title_e, body["paragraphs_zh"] or body["paragraphs"]):
            body = None
        if links:
            ex = extra.get(norm_link(links[0].get("link", "")))
            if ex and valid_paras(title_e, ex.get("paragraphs")) and (
                    not body or ex.get("force")):
                body = {"article_id": 0, "source": ex.get("source", ""),
                        "title": ex.get("title", ""), "url": ex.get("url", ""),
                        "status": "buffer_refill", "paragraphs": ex["paragraphs"],
                        "paragraphs_zh": []}
        if body:
            with_body += 1
        pubs = [l.get("published", "") for l in links if l.get("published")]
        out_events.append({**e, "links": links, "body": body,
                           "published_latest": max(pubs) if pubs else ""})

    # 自动排序写死（用户 2026-12-16 令）：有有效全文自动排前、无全文排后不剔除，
    # 组内按最新发布时间倒序；已看完在浏览器本机隐藏后顺位自动补位（前端过滤），
    # 前100缓冲由 buffer_refill.py/auto_buffer.py 维护，每次重建自动执行本排序并校验。
    out_events.sort(key=lambda e: (0 if e["body"] else 1,), reverse=False)
    # 稳定排序：先按时间倒序，再按有无全文（Python sort 稳定）
    out_events.sort(key=lambda e: e["published_latest"], reverse=True)
    out_events.sort(key=lambda e: 0 if e["body"] else 1)

    censored = sum(1 for e in out_events if e.get("censored"))
    # 已同步已看完: 移出缓冲队列(删缓冲), 顺位补位; 仍保留在列表后部供查
    def _rk(e):
        u0 = e["links"][0].get("link", "") if e["links"] else ""
        return f"{e.get('title_zh') or e.get('title','')}|{u0}"
    out_events.sort(key=lambda e: 1 if _rk(e) in read_ledger else 0)
    censored_list = [e for e in out_events if e.get("censored")
                     and _rk(e) not in read_ledger]
    buffer_front100 = sum(1 for e in censored_list[:100] if e["body"])
    censored_with_body = sum(1 for e in censored_list if e["body"])
    meta = {
        "title": "对照台（静态文字版）",
        "generated_at_beijing": board.get("generated_at_beijing", snap["generated_at_beijing"]),
        "freeze_banner": board.get("freeze_banner", ""),
        "exported_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "source": "app.db board_snapshots 最新快照 + article_cache（只读导出）",
        "counts": {
            "events": len(out_events),
            "censored": censored,
            "with_cached_body": with_body,
            "censored_with_body": censored_with_body,
            "buffer_front100": buffer_front100,
            "summary_only": len(out_events) - with_body,
            "links": sum(len(e["links"]) for e in out_events),
            "articles_total": len(articles),
            "articles_with_body": sum(1 for a in articles if a["paragraphs"]),
        },
    }

    (HERE / "data.json").write_text(
        json.dumps({"meta": meta, "events": out_events, "articles": articles},
                   ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # 每条独立页 article/<id>.html：id=标题+首链哈希，稳定可分享
    esc = html_mod.escape
    art_dir = HERE / "article"
    art_dir.mkdir(exist_ok=True)
    for old in art_dir.glob("*.html"):
        old.unlink()
    slim, seen_ids, first_aid = [], set(), ""
    for e in out_events:
        b = e["body"]
        title = e.get("title_zh") or e.get("title", "")
        u0 = e["links"][0].get("link", "") if e["links"] else ""
        aid = hashlib.sha1(f"{title}|{u0}".encode("utf-8")).hexdigest()[:12]
        n = 2
        while aid in seen_ids:
            aid = hashlib.sha1(f"{title}|{u0}|{n}".encode("utf-8")).hexdigest()[:12]
            n += 1
        seen_ids.add(aid)
        if not first_aid:
            first_aid = aid
        # index.html 只内嵌列表字段（不带正文），正文只进独立页
        slim.append({
            "id": aid, "t": e.get("title", ""), "tz": e.get("title_zh", ""),
            "s": e.get("summary", ""), "sz": e.get("summary_zh", ""),
            "c": 1 if e.get("censored") else 0,
            "tags": e.get("censor_tags", []), "srcs": e.get("sources", []),
            "label": e.get("label", ""), "date": e["published_latest"][:10],
            "u0": u0,
            "lt": " ".join(l.get("title", "") for l in e["links"]),
        })
        # 独立页：直接正文开始，无装饰无说明
        paras = []
        if b and (b["paragraphs_zh"] or b["paragraphs"]):
            paras = b["paragraphs_zh"] or b["paragraphs"]
        elif e.get("summary_zh") or e.get("summary"):
            paras = [e.get("summary_zh") or e.get("summary")]
        # 正文清洗(用户令: 要新闻正文不是广告): 去广告/推广/相关推荐/导航残留
        paras = clean_paras(title, paras)[0]
        body_html = "\n".join(f"<p>{esc(p)}</p>" for p in paras)
        ev_html = ""
        for x in (e.get("censor_evidence") or []):
            u = x.get("snapshot_url") or x.get("url") or ""
            link = (f' <a href="{esc(u, quote=True)}" target="_blank" '
                    f'rel="noopener noreferrer">存档快照</a>'
                    if re.match(r"https?://", u or "") else "")
            ev_html += (f'<p class="meta">被删证据：{esc(x.get("platform", ""))}'
                        f'{" — " + esc(x["removed_reason"]) if x.get("removed_reason") else ""}'
                        f"{link}</p>\n")
        links_html = ""
        if e["links"]:
            items = []
            for l in e["links"]:
                u = l.get("link", "")
                a = (f'<a href="{esc(u, quote=True)}" target="_blank" '
                     f'rel="noopener noreferrer">{esc(l.get("title") or u)}</a>'
                     if re.match(r"https?://", u or "") else esc(l.get("title", "")))
                items.append(f"<li>{esc(l.get('source', ''))} "
                             f"{esc((l.get('published') or '')[:10])} {a}</li>")
            links_html = ('<div class="links"><div class="meta">原文链接：</div><ul>'
                          + "".join(items) + "</ul></div>")
        meta_line = " · ".join(x for x in [
            e["published_latest"][:10],
            "、".join((e.get("sources") or [])[:4]),
            e.get("label", "")] if x)
        desc = re.sub(r"\s+", " ", paras[0])[:140] if paras else title
        page = (ARTICLE_TEMPLATE
                .replace("__DESC__", esc(desc, quote=True))
                .replace("__TITLE__", esc(title))
                .replace("__META__", esc(meta_line))
                .replace("__BODY__", body_html)
                .replace("__EV__", ev_html)
                .replace("__LINKS__", links_html)
                .replace("__RK_JSON__", json.dumps(f"{title}|{u0}", ensure_ascii=False)
                         .replace("</", "<\\/")))
        (art_dir / f"{aid}.html").write_text(page, encoding="utf-8")

    payload = json.dumps({"meta": meta, "events": slim},
                         ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</", "<\\/").replace("<!--", "<\\!--")
    html = TEMPLATE.replace("__DATA_JSON__", payload)
    (HERE / "index.html").write_text(html, encoding="utf-8")
    # 校验: 默认视图第一条必须有有效全文, 前100缓冲必须满100
    assert censored_list and censored_list[0]["body"], "第一条无全文, 排序/缓冲异常"
    assert buffer_front100 == 100, f"前100缓冲不满: {buffer_front100}/100, 先跑 buffer_refill.py"
    print("buffer check ok: first=", censored_list[0].get("title_zh") or censored_list[0].get("title"),
          "front100=", buffer_front100, "censored_with_body=", censored_with_body)
    print(json.dumps(meta["counts"], ensure_ascii=False))
    for name in ("data.json", "index.html"):
        print(name, (HERE / name).stat().st_size, "bytes")
    print("article pages", len(seen_ids), "first", first_aid)


TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>对照台（静态文字版）</title>
<style>
:root{--bg:#fff;--card:#fff;--tx:#1a1a1a;--mut:#666;--bd:#ddd;--acc:#b91c1c}
@media(prefers-color-scheme:dark){:root{--bg:#141414;--card:#141414;--tx:#eee;--mut:#aaa;--bd:#383838;--acc:#f87171}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);font:22px/1.75 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
header,main{max-width:820px;margin:0 auto;padding:0 14px}
h1{font-size:1.35em;margin:18px 0 4px}
.bar{position:sticky;top:0;background:var(--bg);padding:10px 0;border-bottom:1px solid var(--bd);display:flex;flex-wrap:wrap;gap:8px;align-items:center;z-index:5}
button{font:inherit;font-size:.88em;padding:6px 14px;border:1px solid var(--bd);background:var(--card);color:var(--tx);cursor:pointer}
button.on{background:var(--acc);border-color:var(--acc);color:#fff;font-weight:600}
input[type=search]{font:inherit;font-size:.88em;flex:1;min-width:140px;padding:6px 12px;border:1px solid var(--bd);background:var(--card);color:var(--tx)}
#stat{color:var(--mut);font-size:.82em;padding:10px 2px}
.card{border-bottom:1px solid var(--bd);padding:14px 0;margin:0}
.card h2{font-size:1.05em;line-height:1.5;margin:0}
.card h2 a{color:var(--tx);text-decoration:none}
.card.read h2 a{color:var(--mut)}
.meta{color:var(--mut);font-size:.78em;margin:6px 0;display:flex;flex-wrap:wrap;gap:4px;align-items:center}
.pager{display:flex;gap:8px;align-items:center;justify-content:center;margin:4px 0 28px}
.pager button{padding:10px 22px}
.pager button:disabled{opacity:.4}
.readbtn{margin-left:auto}
.readbtn.on{background:var(--acc);border-color:var(--acc);color:#fff}
#topBtn{position:fixed;right:14px;top:64px;z-index:60;padding:10px 14px;font-weight:700}
</style>
</head>
<body>
<header>
<h1>对照台（静态文字版）</h1>
<div class="bar">
<button id="tabC" class="on">被删民生/审查</button>
<button id="tabA">全部</button>
<input type="search" id="q" placeholder="搜索标题/摘要/来源…" aria-label="搜索">
<button id="fontDown" aria-label="字体调小">A-</button>
<button id="fontUp" aria-label="字体调大">A+</button>
</div>
<div id="stat"></div>
</header>
<main id="list"></main>
<button id="topBtn" aria-label="回顶部">↑ TOP</button>
<script type="application/json" id="data">__DATA_JSON__</script>
<script>
"use strict";
var D=JSON.parse(document.getElementById("data").textContent);
var EV=D.events,PAGE=30,tab="c",kw="",page=1,filtered=[];
var READ={};try{READ=JSON.parse(localStorage.getItem("dzt-read")||"{}")}catch(e){}
function readKey(e){return (e.tz||e.t)+"|"+(e.u0||"")}
function saveRead(){try{localStorage.setItem("dzt-read",JSON.stringify(READ))}catch(e){}}
function queueSync(e){try{var q=JSON.parse(localStorage.getItem("dzt-read-sync-queue")||"[]");
 q.push({title:e.t,title_zh:e.tz,sources:e.srcs,links:[{source:(e.srcs[0]||""),title:e.tz||e.t,link:e.u0}],at:Date.now()});
 localStorage.setItem("dzt-read-sync-queue",JSON.stringify(q))}catch(err){}}
function $(id){return document.getElementById(id)}
function el(tag,cls,text){var n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=text;return n}
var FS=[16,18,20,22,24,26,28],fsi=3;
try{var sv=parseInt(localStorage.getItem("dzt-font"),10);var ix=FS.indexOf(sv);if(ix>=0)fsi=ix}catch(e){}
function applyFont(){document.body.style.fontSize=FS[fsi]+"px";
 try{localStorage.setItem("dzt-font",String(FS[fsi]))}catch(e){}}
applyFont();
$("fontDown").onclick=function(){if(fsi>0){fsi--;applyFont()}};
$("fontUp").onclick=function(){if(fsi<FS.length-1){fsi++;applyFont()}};
function setTab(t){tab=t;$("tabC").className=t==="c"?"on":"";$("tabA").className=t==="a"?"on":"";apply()}
$("tabC").onclick=function(){setTab("c")};
$("tabA").onclick=function(){setTab("a")};
var timer=null;
$("q").oninput=function(){clearTimeout(timer);var v=this.value;
 timer=setTimeout(function(){kw=v.trim().toLowerCase();apply()},200)};
function match(e){
 if(READ[readKey(e)])return false;
 if(tab==="c"&&!e.c)return false;
 if(!kw)return true;
 var hay=(e.t+" "+e.tz+" "+e.s+" "+e.sz+" "+e.srcs.join(" ")+" "+e.tags.join(" ")+
  " "+e.lt).toLowerCase();
 return hay.indexOf(kw)>=0;
}
function card(e){
 var c=el("article","card");
 var h=el("h2"),a=el("a",null,e.tz||e.t);
 a.href="article/"+e.id+".html";h.appendChild(a);c.appendChild(h);
 var m=el("div","meta");
 m.appendChild(document.createTextNode((e.date?e.date+" · ":"")+
  (e.srcs.slice(0,4).join("、")||"")+(e.label?" · "+e.label:"")));
 var rk=readKey(e),rb=el("button","readbtn","已看完");
 rb.onclick=function(ev){ev.stopPropagation();
  READ[rk]=1;saveRead();queueSync(e);apply(true)};
 m.appendChild(rb);
 c.appendChild(m);
 return c;
}
function renderPage(){
 var list=$("list");list.textContent="";
 var pages=Math.max(1,Math.ceil(filtered.length/PAGE));
 if(page>pages)page=pages;if(page<1)page=1;
 var frag=document.createDocumentFragment();
 var start=(page-1)*PAGE,end=Math.min(start+PAGE,filtered.length);
 for(var i=start;i<end;i++)frag.appendChild(card(filtered[i]));
 list.appendChild(frag);
 var pager=el("div","pager");
 var prev=el("button",null,"上一页");prev.disabled=page<=1;
 prev.onclick=function(){page--;renderPage();window.scrollTo(0,0)};
 var info=el("span",null,"第 "+page+" / "+pages+" 页");
 var next=el("button",null,"下一页");next.disabled=page>=pages;
 next.onclick=function(){page++;renderPage();window.scrollTo(0,0)};
 pager.appendChild(prev);pager.appendChild(info);pager.appendChild(next);
 list.appendChild(pager);
 $("stat").textContent=(tab==="c"?"被删民生/审查":"全部事件")+
  (kw?" · 搜索「"+kw+"」":"")+"：共 "+filtered.length+" 条 · 第 "+page+"/"+pages+" 页";
}
function apply(keepPage){
 filtered=EV.filter(match);if(!keepPage)page=1;renderPage();
}
apply();
var topBtn=document.getElementById("topBtn");

topBtn.onclick=function(){window.scrollTo({top:0,behavior:"smooth"})};
</script>
</body>
</html>
"""

ARTICLE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<meta name="description" content="__DESC__">
<title>__TITLE__</title>
<style>
:root{--bg:#fff;--tx:#1a1a1a;--mut:#666;--bd:#ddd;--acc:#b91c1c}
@media(prefers-color-scheme:dark){:root{--bg:#141414;--tx:#eee;--mut:#aaa;--bd:#383838;--acc:#f87171}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);font:22px/1.75 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
header,main{max-width:820px;margin:0 auto;padding:0 14px}
.bar{position:sticky;top:0;background:var(--bg);padding:10px 0;border-bottom:1px solid var(--bd);display:flex;gap:8px;align-items:center;z-index:5}
.bar a{color:var(--tx);text-decoration:none;font-size:.88em;padding:6px 14px;border:1px solid var(--bd)}
button{font:inherit;font-size:.88em;padding:6px 14px;border:1px solid var(--bd);background:var(--bg);color:var(--tx);cursor:pointer}
button.on{background:var(--acc);border-color:var(--acc);color:#fff}
#readBtn{margin-left:auto;background:var(--acc);border-color:var(--acc);color:#fff;font-weight:700}
h1{font-size:1.2em;line-height:1.5;margin:16px 0 4px}
.meta{color:var(--mut);font-size:.78em;margin:6px 0}
main p{margin:0 0 .9em;word-break:break-word}
.links{font-size:.85em;margin:18px 0 32px}
.links a,.meta a{color:var(--acc);word-break:break-all}
.links li{margin-bottom:6px}
#topBtn{position:fixed;right:14px;top:64px;z-index:60;padding:10px 14px;font-weight:700}
</style>
</head>
<body>
<header><nav class="bar" aria-label="文章工具">
<a href="../index.html">← 返回列表</a>
<button id="fontDown" aria-label="字体调小">A-</button>
<button id="fontUp" aria-label="字体调大">A+</button>
<button id="readBtn">已看完</button>
</nav></header>
<main>
<article>
<h1>__TITLE__</h1>
<p class="meta">__META__</p>
__BODY__
__EV__
__LINKS__
</article>
</main>
<button id="topBtn" aria-label="回顶部">↑ TOP</button>
<script>
"use strict";
var RK=__RK_JSON__;
var FS=[16,18,20,22,24,26,28],fsi=3;
try{var sv=parseInt(localStorage.getItem("dzt-font"),10);var ix=FS.indexOf(sv);if(ix>=0)fsi=ix}catch(e){}
function applyFont(){document.body.style.fontSize=FS[fsi]+"px";
 try{localStorage.setItem("dzt-font",String(FS[fsi]))}catch(e){}}
applyFont();
document.getElementById("fontDown").onclick=function(){if(fsi>0){fsi--;applyFont()}};
document.getElementById("fontUp").onclick=function(){if(fsi<FS.length-1){fsi++;applyFont()}};
var READ={};try{READ=JSON.parse(localStorage.getItem("dzt-read")||"{}")}catch(e){}
var rb=document.getElementById("readBtn");
function paint(){rb.textContent=READ[RK]?"✓ 已看完":"已看完";rb.className=READ[RK]?"on":"";rb.disabled=!!READ[RK]}
paint();
rb.onclick=function(){
 READ[RK]=1;
 try{localStorage.setItem("dzt-read",JSON.stringify(READ));
 var q=JSON.parse(localStorage.getItem("dzt-read-sync-queue")||"[]");
 q.push({rk:RK,at:Date.now()});localStorage.setItem("dzt-read-sync-queue",JSON.stringify(q))}catch(e){}
 paint();
 location.href="../index.html"};
var topBtn=document.getElementById("topBtn");

topBtn.onclick=function(){window.scrollTo({top:0,behavior:"smooth"})};
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
