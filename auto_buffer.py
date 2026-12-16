#!/usr/bin/env python3
"""自动维护前100全文缓冲并推送静态版（纯脚本，用户 2026-12-16 令）。

流程: buffer_refill 补齐前100+余量 -> build 自动排序重建(内含第一条/前100校验)
      -> GitHub API 推送变更文件 -> 公链实测第一条正文。失败跳过记日志不中断整轮。
删旧增新: 已看完条目浏览器本机隐藏自动补位; 缓冲余量30条顶位, 本脚本顺位补新全文。
定时: duizhaotai-buffer.timer 每天北京时间06:30一次(01:00-06:30休息窗后首点)。
用法: python3 auto_buffer.py [--no-push]
"""
import hashlib, json, subprocess, sys, time, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = "shuhgty-afk/dui-zhao-tai"
CLIENT = Path("~/workspace/custom-connectors/custom.github-token/bin/github_api.py").expanduser()
LOG = HERE / "auto_buffer.log"
PY = str(Path("~/workspace/scripts/venv/bin/python").expanduser())

def log(msg):
    line = f"{datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")

def run(cmd, timeout=900):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    tail = (r.stdout + r.stderr).strip().splitlines()[-5:]
    for t in tail:
        log("  " + t[:200])
    return r.returncode

def gh(method, path, payload=None):
    tmp = HERE / ".gh_payload.json"
    cmd = ["python3", str(CLIENT), method.upper(), path]
    if payload is not None:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        cmd += ["--body-file", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"gh {method} {path}: {r.stderr[-300:]} {r.stdout[-300:]}")
    return json.loads(r.stdout)["body"]

def blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()

def push():
    ref = gh("get", f"/repos/{REPO}/git/ref/heads/main")
    head = ref["object"]["sha"]
    commit = gh("get", f"/repos/{REPO}/git/commits/{head}")
    base_tree = commit["tree"]["sha"]
    tree = gh("get", f"/repos/{REPO}/git/trees/{base_tree}?recursive=1")
    remote = {x["path"]: x["sha"] for x in tree["tree"] if x["type"] == "blob"}
    # 用户 2026-12-16 17:17 规则: 静态更新过就同步 GitHub——页面与部署文件一并推,
    # 只推 index/article 会让仓库里的脚本与本地漂移。data.json 全量数据不上传。
    deploy = ["build.py", "auto_buffer.py", "buffer_refill.py", "quality.py",
              "extract_v2.py", "README.md",
              "duizhaotai-buffer.service", "duizhaotai-buffer.timer"]
    files = ([HERE / "index.html"]
             + [HERE / n for n in deploy if (HERE / n).exists()]
             + sorted((HERE / "article").glob("*.html")))
    changed = []
    for f in files:
        rel = str(f.relative_to(HERE))
        data = f.read_bytes()
        if remote.get(rel) != blob_sha(data):
            changed.append((rel, data))
    local_rels = {str(f.relative_to(HERE)) for f in files}
    deletions = [rel for rel in remote
                 if rel.startswith("article/") and rel.endswith(".html")
                 and rel not in local_rels]
    log(f"push: {len(changed)} changed files, {len(deletions)} deletions")
    if not changed and not deletions:
        return head
    # 分批建 tree(内嵌内容), 链式 base_tree, 最后一次 commit
    cur_tree = base_tree
    for i in range(0, len(changed), 150):
        batch = changed[i:i + 150]
        entries = [{"path": rel, "mode": "100644", "type": "blob",
                    "content": data.decode("utf-8")} for rel, data in batch]
        if i == 0:
            entries += [{"path": rel, "mode": "100644", "type": "blob",
                         "sha": None} for rel in deletions]
        cur_tree = gh("post", f"/repos/{REPO}/git/trees",
                      {"base_tree": cur_tree, "tree": entries})["sha"]
        log(f"  tree batch {i // 150 + 1}: {len(batch)} files")
    new_commit = gh("post", f"/repos/{REPO}/git/commits", {
        "message": "auto buffer: refill front100 + resort + TOP/read-home",
        "tree": cur_tree, "parents": [head]})["sha"]
    gh("patch", f"/repos/{REPO}/git/refs/heads/main", {"sha": new_commit})
    log(f"pushed commit {new_commit}")
    return new_commit

def verify():
    data = json.loads((HERE / "data.json").read_text(encoding="utf-8"))
    first = [e for e in data["events"] if e.get("censored")][0]
    title = first.get("title_zh") or first.get("title")
    aid = hashlib.sha1(f"{title}|{first['links'][0]['link']}".encode()).hexdigest()[:12]
    for attempt in range(6):
        try:
            with urllib.request.urlopen(
                    f"https://shuhgty-afk.github.io/dui-zhao-tai/article/{aid}.html",
                    timeout=20) as r:
                page = r.read().decode("utf-8", "ignore")
            import re
            paras = re.findall(r"<p>(.*?)</p>", page, re.S)
            chars = sum(len(re.sub("<[^>]+>", "", p)) for p in paras)
            if "topBtn" in page and chars >= 300:
                log(f"verify ok first={title} chars={chars} aid={aid}")
                return True
            log(f"verify retry {attempt}: chars={chars} top={'topBtn' in page}")
        except Exception as e:
            log(f"verify retry {attempt}: {e}")
        time.sleep(15)
    log("verify FAILED (Pages may still be building)")
    return False

def selfcheck():
    """自检: 第一条有全文/前100覆盖/排序/隐藏补位/TOP/置顶已看完。返回问题列表。"""
    import re as _re
    problems = []
    data = json.loads((HERE / "data.json").read_text(encoding="utf-8"))
    counts = data["meta"]["counts"]
    if counts.get("buffer_front100") != 100:
        problems.append(f"front100={counts.get('buffer_front100')}")
    censored = [e for e in data["events"] if e.get("censored")]
    if not censored or not censored[0].get("body"):
        problems.append("first_no_body")
    seen_no_body = False
    for e in data["events"]:
        if not e.get("body"):
            seen_no_body = True
        elif seen_no_body:
            problems.append("sort_order_broken"); break
    idx = (HERE / "index.html").read_text(encoding="utf-8")
    for token, name in [("topBtn", "index_TOP"), ("dzt-read", "hide_read"),
                        ("已看完", "read_btn"), ("dzt-read-sync-queue", "read_sync_queue")]:
        if token not in idx:
            problems.append(name)
    first = censored[0]
    title = first.get("title_zh") or first.get("title")
    aid = hashlib.sha1(f"{title}|{first['links'][0]['link']}".encode()).hexdigest()[:12]
    page = (HERE / "article" / f"{aid}.html").read_text(encoding="utf-8")
    for token, name in [("topBtn", "article_TOP"), ("readBtn", "article_read_top"),
                        ('location.href="../index.html"', "read_return_home")]:
        if token not in page:
            problems.append(name)
    paras = _re.findall(r"<p>(.*?)</p>", page, _re.S)
    chars = sum(len(_re.sub("<[^>]+>", "", x)) for x in paras)
    if chars < 300:
        problems.append(f"first_chars={chars}")
    # 前100逐条质量全查 + 广告零残留(用户令: 不过不推送)
    from quality import assess as _assess
    for _i, _e in enumerate(censored[:100]):
        _b = _e.get("body")
        if not _b:
            problems.append(f"front100[{_i}]_no_body"); continue
        _a = _assess(_e.get("title_zh") or _e.get("title"),
                     _b.get("paragraphs_zh") or _b.get("paragraphs"))
        if not _a["ok"]:
            problems.append(f"front100[{_i}]_quality:{_a['reasons']}")
        _aid = hashlib.sha1(
            f"{_e.get('title_zh') or _e.get('title')}|{_e['links'][0]['link']}".encode()
        ).hexdigest()[:12]
        _pg = (HERE / "article" / f"{_aid}.html").read_text(encoding="utf-8")
        for token in ("详情点击", "相关阅读", "推荐阅读", "扫码关注", "下载APP",
                      "关注公众号", "商务合作", "广告投放"):
            if token in _pg:
                problems.append(f"front100[{_i}]_ad_residue:{token}")
    log(f"selfcheck problems={problems or 'none'} first_chars={chars}")
    return problems


def main():
    _now = datetime.now(timezone(timedelta(hours=8)))
    if "--force" not in sys.argv and (60 <= _now.hour * 60 + _now.minute < 390):
        log("rest window 01:00-06:30 skip")
        return
    log("=== auto_buffer start ===")
    # 静态已看完同步导入: read_sync_queue.json(静态回传队列) -> 台账删缓冲补位
    # + 生成看板 markSeen 待同步清单(主端经看板动作调用, 与静态一致)
    qpath = HERE / "read_sync_queue.json"
    if qpath.exists():
        queue = json.loads(qpath.read_text(encoding="utf-8"))
        ledger_path = HERE / "read_ledger.json"
        ledger = set(json.loads(ledger_path.read_text(encoding="utf-8"))
                     if ledger_path.exists() else [])
        pending = []
        for item in queue:
            rk = item.get("rk") or f"{item.get('title_zh') or item.get('title','')}|{(item.get('links') or [{}])[0].get('link','')}"
            if rk not in ledger:
                ledger.add(rk); pending.append(item)
        ledger_path.write_text(json.dumps(sorted(ledger), ensure_ascii=False), encoding="utf-8")
        # 永久删除台账: build 排除 + 删缓冲 extra_bodies; 看板待删清单供主端调
        # deleteEventsPermanently 同步服务端看板(静态无后端不能直连)
        del_path = HERE / "deleted_ledger.json"
        deleted = set(json.loads(del_path.read_text(encoding="utf-8"))
                      if del_path.exists() else [])
        for item in pending:
            rk = item.get("rk") or f"{item.get('title_zh') or item.get('title','')}|{(item.get('links') or [{}])[0].get('link','')}"
            deleted.add(rk)
        del_path.write_text(json.dumps(sorted(deleted), ensure_ascii=False), encoding="utf-8")
        (HERE / "board_delete_pending.json").write_text(
            json.dumps(pending, ensure_ascii=False, indent=1), encoding="utf-8")
        qpath.rename(HERE / "read_sync_queue.done.json")
        log(f"read sync imported={len(pending)} ledger={len(ledger)} board_pending={len(pending)}")
    rc = run([PY, "-u", str(HERE / "buffer_refill.py"),
              "--target", "100", "--slack", "30", "--max-try", "80"])
    log(f"refill rc={rc}")
    rc = run(["python3", str(HERE / "build.py")])
    log(f"build rc={rc}")
    if rc != 0:
        log("build failed, stop"); return
    problems = selfcheck()
    if problems:  # 自检不过自动修一轮: 再补抓+重建+复检
        log(f"selfcheck fail {problems}, auto-fix round")
        run([PY, "-u", str(HERE / "buffer_refill.py"),
             "--target", "100", "--slack", "30", "--max-try", "80"])
        run(["python3", str(HERE / "build.py")])
        problems = selfcheck()
        if problems:
            log(f"selfcheck still fail {problems}, stop before push"); return
    if "--no-push" not in sys.argv:
        try:
            push()
        except Exception as e:
            log(f"push failed: {e}"); return
        verify()
    log("=== auto_buffer done ===")

if __name__ == "__main__":
    main()
