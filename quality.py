#!/usr/bin/env python3
"""正文质量门（共享）：只留真新闻正文，广告/推广/导航/串文判无全文。

口径（用户 2026-12-16 令）：有些文光爬广告一点正文没有——
广告占比高、有效段不足、与标题无关的，判无全文移出缓冲顺位补抓。
build.py / buffer_refill.py / auto_buffer.py 自检共用本模块，口径一致。
"""
import collections
import re

# 强广告/推广/导航段特征（整段命中即广告段；新闻正文偶含单个词不误杀：
# 只收带行动号召/版式残留的组合特征，不收 价格/购买/注册 等新闻常用词）
AD_PARA = re.compile(
    r"详情点击|点击(查看详情|查看|进入|下载|领取|购买|下单)|相关(阅读|推荐|文章|新闻)|"
    r"推荐阅读|热门推荐|猜你喜欢|扫码(关注|下载|进入|查看)|长按识别|"
    r"关注(我们|公众号|官方)|欢迎关注|微信号[:：]|公众号[:：]|"
    r"下载.{0,10}(APP|App|客户端)|官方客户端|"
    r"商务合作|广告投放|推广合作|招商加盟|代理加盟|加盟热线|"
    r"客服(电话|热线)|咨询热线|联系电话[:：]|"
    r"立即(体验|购买|下单|抢购|报名|咨询)|免费领取|限时优惠|优惠券|加入购物车|"
    r"版权所有|免责声明|付费阅读|订阅专栏|开通会员|"
    r"上一篇|下一篇|返回首页|回到首页|网站地图")
# 段首版式残留（责任编辑等只在段首/短段才算残留，正文引用不误杀）
AD_HEAD = re.compile(
    r"^\s*[\[【#]?\s*(责任编辑|编辑|责编|主编|校对|来源|作者|记者|摄影|撰文|文/图)"
    r"\s*[:：/]")
# 串文/侧栏预告段特征（与标题无关时判串文）
SIDEBAR = re.compile(r"资讯\s*\]|新车预告|上市/首发|本周将迎来|精彩内容|更多精彩|"
                     r"热门(文章|资讯|话题)|排行榜|点击排行")
BOILER_PREFIX = re.compile(
    r"^(?:分享|收藏|点赞|在看|阅读原文|责任编辑|责编|校对|来源|原标题|版权|免责|"
    r"上一篇|下一篇|相关阅读|推荐阅读|延伸阅读|热门推荐|猜你喜欢|扫码|长按|关注|"
    r"Copyright|©|All Rights Reserved)", re.I)
URL_RE = re.compile(r"https?://|www\.\w+\.(com|cn|net|org)")
PHONE_RE = re.compile(r"1[3-9]\d{9}|400[- ]?\d{3}[- ]?\d{4}")


def _grams(title):
    t = title or ""
    t = re.sub(r"【[^】]*】|\[[^\]]*\]", "", t)          # 栏目缀饰
    t = re.sub(r"[（(][^）)]*\d{4}[^）)]*[）)]", "", t)    # 日期后缀
    t = re.sub(r"\d+", "", t)                              # 数字不算相关证据
    t = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", t)
    return {t[i:i + 2] for i in range(len(t) - 1)}


def title_hit(title, text):
    grams = _grams(title)
    hit = sum(1 for g in grams if g in (text or ""))
    return hit, hit / max(len(grams), 1)


def is_ad_para(p):
    p = (p or "").strip()
    if not p:
        return True
    if AD_PARA.search(p):
        return True
    if len(p) <= 60 and AD_HEAD.search(p):
        return True
    # 链接/电话堆砌段：导航或广告落地段
    if len(URL_RE.findall(p)) >= 2 and len(p) <= 300:
        return True
    if PHONE_RE.search(p) and len(p) <= 120:
        return True
    # 短段全是分隔符导航（首页|新闻|体育|...）
    if len(p) <= 80 and p.count("|") + p.count("｜") >= 3:
        return True
    return False


def title_ok(title, text):
    """标题相关度按长度自适应（马维斯2026-12-16）：短标题二元组少，
    硬门槛 hit>=3 会误杀；长标题保留原口径 hit>=3 且 ratio>=0.09。"""
    grams = _grams(title); n = len(grams)
    if n == 0:
        return True, 0, 0.0
    hit = sum(1 for g in grams if g in (text or ""))
    ratio = hit / n
    if n <= 4:
        return hit >= max(1, n // 2), hit, ratio
    return (hit >= 3 and ratio >= 0.09), hit, ratio


def garbled_ratio(text):
    if not text:
        return 1.0
    bad = sum(1 for ch in text if ch == "\ufffd" or 0xE000 <= ord(ch) <= 0xF8FF)
    return bad / len(text)


def _clean_info(title, paras):
    paras = [re.sub(r"[\s\u3000]+", " ", str(p)).strip() for p in (paras or [])]
    paras = [p for p in paras if p]
    info = {"total_chars": sum(len(p) for p in paras), "ad_chars": 0,
            "dup_chars": 0, "boiler_chars": 0, "drop": []}
    grams = _grams(title)
    seen, clean = set(), []
    for idx, p in enumerate(paras):
        p = re.sub(r"^tag:[^ ]+ \d{4}-\d\d-\d\dT[^ ]+ \d{4}-\d\d-\d\dT[^ ]+ ", "", p)
        key = re.sub(r"\s+", "", p)[:80]
        if key in seen:  # 重复段单独计，不算广告（马维斯）
            info["dup_chars"] += len(p); info["drop"].append((idx, "R_DUP", p[:24])); continue
        seen.add(key)
        if is_ad_para(p):
            info["ad_chars"] += len(p); info["drop"].append((idx, "R_AD", p[:24])); continue
        if len(p) <= 120 and BOILER_PREFIX.search(p):
            info["boiler_chars"] += len(p); info["drop"].append((idx, "R_BOILER", p[:24])); continue
        if len(p) >= 80 and SIDEBAR.search(p) and grams and not any(g in p for g in grams):
            info["ad_chars"] += len(p); info["drop"].append((idx, "R_SIDEBAR", p[:24])); continue
        clean.append(p)
    return clean, info


def clean_paras(title, paras):
    """去广告段/串文段/重复段，返回 (干净段, 广告字数, 总字数)。"""
    clean, info = _clean_info(title, paras)
    return clean, info["ad_chars"], info["total_chars"]


def _mixed_warn(paras):
    """串文聚簇只作警告不作门：实测 Jaccard>=0.35 对前100真文误杀63/100
    （同篇段落二元组重合本就低），故只记录 main_ratio 供复盘。"""
    if len(paras) < 4:
        return 1.0
    def grams(t):
        t = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", t)
        return {t[i:i+2] for i in range(len(t)-1)}
    gs = [grams(p) for p in paras]
    par = list(range(len(paras)))
    def find(i):
        while par[i] != i:
            par[i] = par[par[i]]; i = par[i]
        return i
    for i in range(len(paras)):
        for j in range(i+1, len(paras)):
            if gs[i] and gs[j] and len(gs[i] & gs[j]) / max(len(gs[i] | gs[j]), 1) >= 0.35:
                par[find(i)] = find(j)
    sizes = collections.defaultdict(int)
    for i, p in enumerate(paras):
        sizes[find(i)] += len(p)
    return round(max(sizes.values()) / max(sum(sizes.values()), 1), 3)


def ad_threshold(total):
    """广告占比阈值随长度分档（马维斯）：短稿天然高、长稿应更严。"""
    return 0.35 if total < 600 else 0.25 if total < 2000 else 0.20


def assess(title, paras):
    """全文质量判定。ok=True 才算真全文进缓冲。codes 为可聚合 reason 码。"""
    clean, info = _clean_info(title, paras)
    eff = [p for p in clean if len(p) >= 30]
    eff_chars = sum(len(p) for p in eff)
    clean_chars = sum(len(p) for p in clean)
    total = info["total_chars"]
    ad_ratio = info["ad_chars"] / total if total else 1.0
    dup_ratio = info["dup_chars"] / total if total else 0.0
    text = "\n".join(clean)  # 分隔拼接防跨段假二元组
    ok_title, hit, ratio = title_ok(title, text)
    garbled = garbled_ratio(text)
    codes = []
    if clean_chars < 240:
        codes.append("R_SHORT")
    elif eff_chars < 240:
        codes.append("R_EFF_SHORT")
    if len(eff) < 2 and eff_chars < 400:
        codes.append("R_FEW_PARA")
    if ad_ratio > ad_threshold(total):
        codes.append("R_AD_HIGH")
    if dup_ratio > 0.20:
        codes.append("R_DUP_HIGH")
    if not ok_title:
        codes.append("R_TITLE_LOW")
    if garbled > 0.02:
        codes.append("R_GARBLED")
    return {
        "ok": not codes, "codes": codes, "reasons": codes, "clean": clean,
        "clean_chars": clean_chars, "eff_chars": eff_chars,
        "eff_paras": len(eff), "ad_chars": info["ad_chars"], "total_chars": total,
        "ad_ratio": round(ad_ratio, 3), "dup_ratio": round(dup_ratio, 3),
        "garbled": round(garbled, 4), "title_hit": hit,
        "title_ratio": round(ratio, 3), "main_ratio": _mixed_warn(clean),
        "drop": info["drop"],
    }


def valid_paras(title, paras):
    return assess(title, paras)["ok"]
