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
import argparse, json, os, random, re, sys, time
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from urllib.parse import urlsplit
from pathlib import Path
import requests
from bs4 import BeautifulSoup

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build import norm_link  # noqa: E402
from quality import assess, clean_paras, valid_paras  # noqa: E402 共享质量门
from extract_v2 import decode_html, extract_v2, blocks_to_paras  # noqa: E402 马维斯抽取v2

UA = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
      "Accept-Language": "zh-CN,zh;q=0.9"}

def extract(html_text, title=""):
    """马维斯 extract_v2：文本/链接/标点密度选容器+内嵌JSON兜底+块级抽取。"""
    return clean_paras(title, blocks_to_paras(extract_v2(html_text, title=title)))[0]


RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 524}
_host_next = {}


def _retry_after(v):
    if not v:
        return None
    v = str(v).strip()
    if v.isdigit():
        return min(float(v), 120.0)
    try:
        dt = parsedate_to_datetime(v)
        if dt:
            return min(max(0.0, (dt - datetime.now(timezone.utc)).total_seconds()), 120.0)
    except Exception:
        pass
    return None


def fetch(url, title=""):
    """状态码分类+指数退避抖动+Retry-After+每域名最小间隔1.2s（马维斯）。"""
    host = urlsplit(url).netloc
    last = None
    for attempt in range(4):
        wait = _host_next.get(host, 0) - time.time()
        if wait > 0:
            time.sleep(wait)
        _host_next[host] = time.time() + 1.2
        try:
            r = requests.get(url, headers=UA, timeout=(5, 15), allow_redirects=True)
        except (requests.ConnectionError, requests.Timeout,
                requests.exceptions.ChunkedEncodingError) as ex:
            last = ex
            if attempt >= 3:
                raise
            time.sleep(min(30, 1.5 * 2 ** attempt) * (0.6 + 0.8 * random.random()))
            continue
        if r.status_code in RETRY_STATUS and attempt < 3:
            last = requests.HTTPError(f"{r.status_code} {url}")
            ra = _retry_after(r.headers.get("Retry-After"))
            time.sleep(ra if ra is not None else
                       min(30, 1.5 * 2 ** attempt) * (0.6 + 0.8 * random.random()))
            continue
        r.raise_for_status()  # 403/404等硬失败直接顺延下一链接
        return extract(decode_html(r.content, r.headers.get("Content-Type", "")), title)
    raise last


def atomic_write_json(path, obj, indent=None):
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=indent), encoding="utf-8")
    os.replace(tmp, path)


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
    # 失败冷却（马维斯）：24h内失败的排尾，超24h恢复正常顺位，不永久垫底
    now = time.time()
    failed_recent = {x["u0"] for x in log if not x["ok"] and now - x.get("ts", 0) < 86400}
    queue, tail, seen_ids = [], [], set()
    for e in censored:
        if has_body(e) or id(e) in seen_ids:
            continue
        seen_ids.add(id(e))
        u0 = e["links"][0]["link"] if e.get("links") else ""
        (tail if u0 in failed_recent else queue).append(e)
    queue += tail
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
                if valid_paras(title, paras) and chars >= 300 and (not summary or chars > len(summary) * 1.2):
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
        log.append({"ts": time.time(), "title": title, "u0": u0, "ok": bool(got), "err": err,
                    "chars": got["chars"] if got else 0})
        atomic_write_json(extra_path, extra)
        atomic_write_json(log_path, log, indent=1)
        time.sleep(0.5)
    have2 = sum(1 for e in censored if has_body(e))
    print(f"done tried={tried} ok={ok} fail={fail} censored_with_body={have2}")

if __name__ == "__main__":
    main()
