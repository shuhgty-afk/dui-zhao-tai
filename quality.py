#!/usr/bin/env python3
"""正文质量门（共享）：只留真新闻正文，广告/推广/导航/串文判无全文。

口径（用户 2026-12-16 令）：有些文光爬广告一点正文没有——
广告占比高、有效段不足、与标题无关的，判无全文移出缓冲顺位补抓。
build.py / buffer_refill.py / auto_buffer.py 自检共用本模块，口径一致。
"""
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


def clean_paras(title, paras):
    """去广告段/串文段/重复段，返回 (干净段, 广告字数, 总字数)。"""
    paras = [str(p).strip() for p in (paras or []) if str(p).strip()]
    total = sum(len(p) for p in paras)
    grams = _grams(title)
    seen, clean, ad_chars = set(), [], 0
    for p in paras:
        p = re.sub(r"^tag:[^ ]+ \d{4}-\d\d-\d\dT[^ ]+ \d{4}-\d\d-\d\dT[^ ]+ ", "", p)
        if p in seen:
            ad_chars += len(p)
            continue
        seen.add(p)
        if is_ad_para(p):
            ad_chars += len(p)
            continue
        # 串文段：长段与标题零相关且带侧栏预告特征
        if len(p) >= 80 and SIDEBAR.search(p) and grams and \
                not any(g in p for g in grams):
            ad_chars += len(p)
            continue
        clean.append(p)
    return clean, ad_chars, total


def assess(title, paras):
    """全文质量判定。ok=True 才算真全文进缓冲。"""
    clean, ad_chars, total = clean_paras(title, paras)
    eff = [p for p in clean if len(p) >= 30]
    eff_chars = sum(len(p) for p in eff)
    clean_chars = sum(len(p) for p in clean)
    ad_ratio = ad_chars / total if total else 1.0
    hit, ratio = title_hit(title, "".join(clean))
    reasons = []
    if clean_chars < 300:
        reasons.append(f"clean_chars={clean_chars}<300")
    if eff_chars < 300:
        reasons.append(f"eff_chars={eff_chars}<300")
    if len(eff) < 2 and eff_chars < 400:
        reasons.append(f"eff_paras={len(eff)}")
    if ad_ratio > 0.25:
        reasons.append(f"ad_ratio={ad_ratio:.2f}>0.25")
    if hit < 3 or ratio < 0.09:
        reasons.append(f"title_hit={hit}/{ratio:.2f}")
    return {
        "ok": not reasons, "reasons": reasons, "clean": clean,
        "clean_chars": clean_chars, "eff_chars": eff_chars,
        "eff_paras": len(eff), "ad_chars": ad_chars, "total_chars": total,
        "ad_ratio": round(ad_ratio, 3), "title_hit": hit,
        "title_ratio": round(ratio, 3),
    }


def valid_paras(title, paras):
    return assess(title, paras)["ok"]
