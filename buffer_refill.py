#!/usr/bin/env python3
"""对照台静态版全文缓冲补抓（用户 2026-12-16 令：默认缓冲前100，自动删除缓冲增加新全文）。

规则:
  - 默认视图=被删民生/审查。缓冲目标: 该视图排前面 BUFFER_TARGET 条都有全文。
  - 已看完条目在浏览器本机隐藏(缓冲自动删除), 顺位条目顶上; 本脚本按队列顺位
    补抓新全文进缓冲, 维持前100有全文(另备 SLACK 条余量供已看完顶位)。
  - 只抓条目自带原文链接/原版备份链接, 不收转载凑数; 抓不到跳过顺延并记录。
  - 补抓结果存 extra_bodies.json(按事件首链 norm 键), build.py 构建时叠加。
用法: ~/workspace/scripts/venv/bin/python buffer_refill.py [--target 100] [--slack 30]
"""
import argparse, json, re, sys, time
from pathlib import Path
import requests
from bs4 import BeautifulSoup

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build import norm_link  # noqa: E402
from quality import assess, clean_paras, valid_paras  # noqa: E402 共享质量门

UA = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
      "Accept-Language": "zh-CN,zh;q=0.9"}

def title_hit(title, text):
    t = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", title or "")
    grams = {t[i:i+2] for i in range(len(t)-1)}
    hit = sum(1 for g in grams if g in text)
    return hit, hit / max(len(grams), 1)


def extract(html_text, title=""):
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer",
                     "aside", "form", "iframe", "svg", "button"]):
        tag.decompose()
    # 候选容器: article/main 及含最多段落文本的 div/section
    cands = soup.find_all(["article", "main"]) or []
    best, best_len = None, 0
    for c in cands + soup.find_all(["div", "section"]):
        paras = [p.get_text(" ", strip=True) for p in c.find_all("p")]
        total = sum(len(p) for p in paras if len(p) >= 20)
        hit, ratio = title_hit(title, "".join(paras))
        total = total * (0.2 + ratio) + hit * 200
        if total > best_len:
            best, best_len = c, total
    if best is None:
        paras = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
    else:
        paras = [p.get_text(" ", strip=True) for p in best.find_all("p")]
    out, seen = [], set()
    for p in paras:
        p = re.sub(r"\s+", " ", p).strip()
        if len(p) < 20 or p in seen:
            continue
        if re.search(r"^(分享|收藏|点赞|阅读原文|责任编辑|版权所有|Copyright|上一篇|下一篇|相关阅读|推荐阅读)", p):
            continue
        seen.add(p); out.append(p)
    return clean_paras(title, out)[0]

def fetch(url, title=""):
    last = None
    for attempt, wait in enumerate((0, 2, 5, 12)):
        if wait:
            time.sleep(wait)
        try:
            r = requests.get(url, headers=UA, timeout=12, allow_redirects=True)
            if r.status_code in (403, 429, 503) and attempt < 3:
                last = requests.HTTPError(f"{r.status_code} {url}")
                continue
            r.raise_for_status()
            if not r.encoding or r.encoding.lower() in ("iso-8859-1",):
                r.encoding = r.apparent_encoding or "utf-8"
            return extract(r.text, title)
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as ex:
            last = ex
            if attempt >= 3:
                raise
    raise last

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=100)
    ap.add_argument("--slack", type=int, default=30)
    ap.add_argument("--max-try", type=int, default=140)
    args = ap.parse_args()

    data = json.loads((HERE / "data.json").read_text(encoding="utf-8"))
    extra_path = HERE / "extra_bodies.json"
    extra = json.loads(extra_path.read_text(encoding="utf-8")) if extra_path.exists() else {}
    log_path = HERE / "buffer_refill_log.json"
    log = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []

    censored = [e for e in data["events"] if e.get("censored")]
    def has_body(e):
        title = e.get("title_zh") or e.get("title", "")
        u0 = e["links"][0]["link"] if e.get("links") else ""
        ex = extra.get(norm_link(u0))
        if ex and valid_paras(title, ex.get("paragraphs")):
            return True
        b = e.get("body")
        return bool(b and valid_paras(title, b.get("paragraphs_zh") or b.get("paragraphs")))
    have = sum(1 for e in censored if has_body(e))
    need = args.target + args.slack - have
    print(f"censored={len(censored)} with_body={have} target={args.target}+slack{args.slack} need={need}")
    if need <= 0:
        print("buffer full"); return
    failed_recent = {x["u0"] for x in log if not x["ok"]}
    queue = [e for e in censored if not has_body(e)
             and (e["links"][0]["link"] if e.get("links") else "") not in failed_recent]
    queue += [e for e in censored if not has_body(e) and e not in queue]
    # 头部串文强制重抓: 第一篇文章缓存正文以无关侧栏开头
    if censored and norm_link(censored[0]["links"][0]["link"]) not in extra:
        queue = [censored[0]] + [e for e in queue if e is not censored[0]]
    ok = fail = tried = 0
    for e in queue:
        if ok >= need or tried >= args.max_try:
            break
        tried += 1
        title = e.get("title_zh") or e.get("title", "")
        u0 = e["links"][0]["link"] if e.get("links") else ""
        got, err = None, ""
        for l in e.get("links", []):
            url = l.get("link", "")
            if not re.match(r"https?://", url):
                continue
            try:
                paras = fetch(url, title)
                chars = sum(len(p) for p in paras)
                summary = (e.get("summary_zh") or e.get("summary") or "")
                if valid_paras(title, paras) and chars > len(summary) * 1.2:
                    got = {"title": title, "url": url, "source": l.get("source", ""),
                           "paragraphs": paras, "chars": chars}
                    break
                err = f"too_short:{chars}"
            except Exception as ex:
                err = f"{type(ex).__name__}:{str(ex)[:80]}"
            time.sleep(0.5)
        if got:
            extra[norm_link(u0)] = got; ok += 1
            print(f"OK {ok}/{need} {got['chars']}字 {title[:40]}")
        else:
            fail += 1
            print(f"FAIL {err} {title[:40]}")
        log.append({"title": title, "u0": u0, "ok": bool(got), "err": err,
                    "chars": got["chars"] if got else 0})
        extra_path.write_text(json.dumps(extra, ensure_ascii=False), encoding="utf-8")
        log_path.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        time.sleep(0.5)
    have2 = sum(1 for e in censored if has_body(e))
    print(f"done tried={tried} ok={ok} fail={fail} censored_with_body={have2}")

if __name__ == "__main__":
    main()
