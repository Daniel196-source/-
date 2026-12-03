# -*- coding: utf-8 -*-
"""公开数据源抓取层：行情 / 财报 / 近期披露。

A 股：腾讯财经行情、东方财富 F10 财务摘要、东方财富公告
美股：腾讯财经行情、SEC EDGAR XBRL / submissions
港股：腾讯财经行情（财报与披露暂未覆盖，明确标注）
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):
    # 单文件 exe  internally 解压到临时目录，缓存必须放到用户目录才能持久
    USER_DATA = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "StockInsight")
else:
    USER_DATA = BASE_DIR
CACHE_DIR = os.path.join(USER_DATA, ".cache")
os.makedirs(CACHE_DIR, exist_ok=True)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36"
SEC_UA = "StockInsight/1.0 (research; contact: research@example.com)"
MEM_CACHE: dict[str, tuple[float, object]] = {}
DISK_LOCK = threading.Lock()

TRADING_HOURS = {
    "A": (("Asia/Shanghai", [(9, 30, 11, 30), (13, 0, 15, 0)])),
    "HK": (("Asia/Hong_Kong", [(9, 30, 12, 0), (13, 0, 16, 0)])),
    "US": (("America/New_York", [(9, 30, 16, 0)])),
}


def http_get(url: str, *, headers: dict | None = None, timeout: int = 20,
             encoding: str | None = None, retries: int = 3):
    last = None
    for attempt in range(retries):
        try:
            r = requests.get(url, timeout=timeout, headers=headers or {"User-Agent": UA})
            r.raise_for_status()
            if encoding:
                r.encoding = encoding
            return r
        except Exception as exc:  # noqa: BLE001 - 网络层多种异常统一重试
            last = exc
            if attempt < retries - 1:
                time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"请求失败：{last}")


def cached(key: str, ttl: int, producer):
    now = time.time()
    hit = MEM_CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = producer()
    MEM_CACHE[key] = (now, value)
    return value


def disk_cached(filename: str, ttl: int, producer):
    path = os.path.join(CACHE_DIR, filename)
    try:
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < ttl:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
    except Exception:  # noqa: BLE001
        pass
    with DISK_LOCK:
        hit = MEM_CACHE.get("disk:" + filename)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        value = producer()
        MEM_CACHE["disk:" + filename] = (time.time(), value)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(value, fh, ensure_ascii=False)
        except Exception:  # noqa: BLE001
            pass
        return value


# ---------------------------------------------------------------------------
# 标的代码识别
# ---------------------------------------------------------------------------
def detect_market(raw: str) -> dict:
    s = (raw or "").strip().upper().replace(" ", "")
    s = re.sub(r"\.(SH|SZ|BJ|SS|US)$", "", s)
    result = {"input": raw, "market": None, "symbol": s, "tencent": None,
              "secucode": None, "name": "", "error": None}

    if re.fullmatch(r"\d{6}", s):
        if s[0] in "69":
            result.update(market="A", tencent="sh" + s, secucode=s + ".SH")
        elif s[0] in "03":
            result.update(market="A", tencent="sz" + s, secucode=s + ".SZ")
        elif s[0] in "48":
            result.update(market="A", tencent="bj" + s, secucode=s + ".BJ")
        else:
            result["error"] = "无法识别的 A 股代码（应为 6 位数字）"
        return result

    if re.fullmatch(r"0?\d{4,5}", s) or s.endswith(".HK"):
        digits = s.replace(".HK", "").lstrip("0") or "0"
        hk = str(int(digits)).zfill(5) if digits.isdigit() else digits
        result.update(market="HK", symbol=hk, tencent="hk" + hk)
        return result

    if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", s):
        ticker = s.replace(".OQ", "").replace(".O", "").replace(".N", "")
        result.update(market="US", symbol=ticker, tencent="us" + ticker)
        return result

    result["error"] = "无法识别代码，请输入 6 位 A 股代码、美股 ticker（如 AAPL）或港股代码（如 00700）"
    return result


def resolve_name(info: dict) -> str:
    """用东方财富搜索接口补充证券简称，失败时回退行情接口返回的简称。"""
    if info.get("name"):
        return info["name"]
    keyword = info["symbol"]
    try:
        url = ("https://searchapi.eastmoney.com/api/suggest/get?input=" + keyword +
               "&type=14&token=D43BF722C8E33BDC906FB84D85E326E8&count=10")
        data = http_get(url, timeout=12, retries=2).json()
        rows = (data.get("QuotationCodeTable") or {}).get("Data") or []
        for row in rows:
            if row.get("Code", "").upper() == keyword.upper():
                return row.get("Name") or ""
    except Exception:  # noqa: BLE001
        pass
    return ""


# ---------------------------------------------------------------------------
# 行情
# ---------------------------------------------------------------------------
def _parse_ts(raw: str, market: str):
    try:
        raw = raw.strip()
        if market == "A":
            return datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        if market == "HK":
            return datetime.strptime(raw, "%Y/%m/%d %H:%M:%S").replace(tzinfo=ZoneInfo("Asia/Hong_Kong"))
        return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo("America/New_York"))
    except Exception:  # noqa: BLE001
        return None


def _market_status(market: str, ts: datetime | None) -> str:
    if ts is None:
        return "行情时点未知"
    tz_name, sessions = TRADING_HOURS[market]
    now = datetime.now(ZoneInfo(tz_name))
    local = ts.astimezone(ZoneInfo(tz_name))
    if local.date() < now.date():
        return f"休市（最近收盘 {local:%m-%d %H:%M}）"
    minutes = local.hour * 60 + local.minute
    for start_h, start_m, end_h, end_m in sessions:
        if start_h * 60 + start_m <= minutes <= end_h * 60 + end_m:
            return "盘中"
    if minutes < min(s[0] * 60 + s[1] for s in sessions):
        return "盘前"
    return "已收盘"


def _fnum(value, default=None):
    try:
        if value in (None, "", "-", "null"):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _fmt_cap(value, unit="亿元"):
    if value is None:
        return "—"
    if value >= 10000:
        return f"{value / 10000:.2f}万亿{unit[2:] if len(unit) > 2 else unit}"
    return f"{value:,.2f}{unit}"


def fetch_quote(info: dict) -> dict:
    symbol = info["tencent"]
    r = http_get("https://qt.gtimg.cn/q=" + symbol,
                 headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"},
                 encoding="gbk", timeout=20)
    match = re.search(r'="(.*)"', r.text.strip(), re.S)
    if not match or "~" not in match.group(1):
        raise RuntimeError("行情接口未返回有效数据")
    f = match.group(1).split("~")
    if len(f) < 40:
        raise RuntimeError("行情数据字段不完整")

    market = info["market"]
    price = _fnum(f[3])
    prev = _fnum(f[4], 0) or 0
    high52 = _fnum(f[67] if market == "A" else f[48])
    low52 = _fnum(f[68] if market == "A" else f[49])
    position = None
    if price and high52 and low52 and high52 > low52:
        position = round((price - low52) / (high52 - low52) * 100, 1)

    ts = _parse_ts(f[30], market)
    currency = {"A": "CNY", "US": "USD", "HK": "HKD"}[market]
    cap_unit = {"A": "亿元", "US": "亿美元", "HK": "亿港元"}[market]
    total_cap = _fnum(f[45])
    float_cap = _fnum(f[44])

    return {
        "name": f[1] or info.get("name") or info["symbol"],
        "symbol": info["symbol"],
        "market": market,
        "price": price,
        "change": _fnum(f[31]),
        "change_pct": _fnum(f[32]),
        "prev_close": prev or None,
        "open": _fnum(f[5]),
        "high": _fnum(f[33]),
        "low": _fnum(f[34]),
        "amplitude": _fnum(f[43]),
        "volume": _fnum(f[36]),
        "amount": _fnum(f[37]),
        "turnover_rate": _fnum(f[38]),
        "pe": _fnum(f[39]),
        "pb": _fnum(f[46]) if market == "A" else None,
        "total_cap": total_cap,
        "total_cap_text": _fmt_cap(total_cap, cap_unit),
        "float_cap": float_cap,
        "float_cap_text": _fmt_cap(float_cap, cap_unit),
        "high52": high52,
        "low52": low52,
        "range_position": position,
        "currency": currency,
        "quote_time": ts.strftime("%Y-%m-%d %H:%M:%S") if ts else f[30],
        "status": _market_status(market, ts),
        "source": "腾讯财经行情接口 qt.gtimg.cn",
        "source_time": ts.strftime("%Y-%m-%d %H:%M:%S") if ts else f[30],
    }


# ---------------------------------------------------------------------------
# A 股财报：东方财富 F10 主要财务指标
# ---------------------------------------------------------------------------
def _a_financials(info: dict) -> dict:
    secucode = info["secucode"]
    url = ("https://datacenter.eastmoney.com/securities/api/data/v1/get?"
           "reportName=RPT_F10_FINANCE_MAINFINADATA&columns=ALL&filter=(SECUCODE%3D%22" +
           secucode + "%22)&pageNumber=1&pageSize=8&sortTypes=-1&sortColumns=REPORT_DATE&"
           "source=HSF10&client=PC")
    data = http_get(url, timeout=25).json()
    rows = ((data.get("result") or {}).get("data")) or []
    if not rows:
        raise RuntimeError("东方财富未返回该代码的财务数据")

    periods = []
    for row in rows:
        def num(key):
            v = row.get(key)
            return round(float(v), 4) if isinstance(v, (int, float)) else None

        periods.append({
            "label": row.get("REPORT_DATE_NAME") or row.get("REPORT_TYPE") or "",
            "report_type": row.get("REPORT_TYPE") or "",
            "end": (row.get("REPORT_DATE") or "")[:10],
            "notice": (row.get("NOTICE_DATE") or "")[:10],
            "revenue": num("TOTALOPERATEREVE"),
            "net_profit": num("PARENTNETPROFIT"),
            "deduct_profit": num("KCFJCXSYJLR"),
            "revenue_yoy": num("TOTALOPERATEREVETZ"),
            "net_yoy": num("PARENTNETPROFITTZ"),
            "deduct_yoy": num("KCFJCXSYJLRTZ"),
            "single_revenue_yoy": num("DJD_TOI_YOY"),
            "single_net_yoy": num("DJD_DPNP_YOY"),
            "gross_margin": num("XSMLL"),
            "net_margin": num("XSJLL"),
            "roe": num("ROEJQ"),
            "debt_ratio": num("ZCFZL"),
            "eps": num("EPSJB"),
            "currency": row.get("CURRENCY") or "CNY",
        })
    periods.sort(key=lambda p: p["end"] or "")
    return {
        "basis": "累计口径（财报披露值）",
        "unit": "亿元",
        "scale": 1e8,
        "periods": periods,
        "source": "东方财富 F10 主要财务指标（经公开接口）",
        "note": "报告期为累计口径；单季同比取自东方财富 DJD 字段。",
    }


# ---------------------------------------------------------------------------
# 美股财报：SEC EDGAR XBRL
# ---------------------------------------------------------------------------
def _sec_ticker_map() -> dict:
    def producer():
        r = http_get("https://www.sec.gov/files/company_tickers.json",
                     headers={"User-Agent": SEC_UA}, timeout=30)
        data = r.json()
        return {v["ticker"].upper(): {"cik": int(v["cik_str"]), "title": v["title"]}
                for v in data.values()}
    return disk_cached("sec_tickers.json", 7 * 86400, producer)


def _sec_companyfacts(cik: int) -> dict:
    def producer():
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
        return http_get(url, headers={"User-Agent": SEC_UA}, timeout=45).json()
    return disk_cached(f"sec_facts_{cik}.json", 12 * 3600, producer)


def _fact_series(facts: dict, tags: list[str]) -> list[dict]:
    gaap = facts.get("facts", {}).get("us-gaap", {})
    chosen = None
    for tag in tags:
        node = gaap.get(tag)
        if node and node.get("units", {}).get("USD"):
            chosen = node["units"]["USD"]
            break
    if not chosen:
        return []
    by_period = {}
    for item in chosen:
        if item.get("form") not in ("10-K", "10-Q") or not item.get("start") or not item.get("end"):
            continue
        try:
            days = (datetime.strptime(item["end"], "%Y-%m-%d") -
                    datetime.strptime(item["start"], "%Y-%m-%d")).days
        except ValueError:
            continue
        if days <= 0:
            continue
        key = (item["start"], item["end"])
        prior = by_period.get(key)
        if prior is None or (item.get("filed") or "") > (prior.get("filed") or ""):
            by_period[key] = {**item, "days": days}
    return list(by_period.values())


def _quarter_series(series: list[dict], limit: int = 9) -> list[dict]:
    """从 XBRL 事实中整理单季序列；10-K 常不单列 Q4，用年报减去前三季推导。"""
    quarters = [dict(x, derived=False) for x in series if 60 <= x["days"] <= 110]
    annuals = [x for x in series if x["days"] >= 300 and x.get("form") == "10-K"]
    for ann in annuals:
        parts = [q for q in quarters if ann["start"] <= q["end"] <= ann["end"]
                 and q["end"] != ann["end"]]
        if len(parts) == 3 and not any(q["end"] == ann["end"] for q in quarters):
            quarters.append(dict(ann, start=parts[-1]["end"], val=ann["val"] - sum(p["val"] for p in parts),
                                 derived=True))
    # 同一结束日去重，优先采用直接披露值
    by_end = {}
    for q in quarters:
        cur = by_end.get(q["end"])
        if cur is None or (cur.get("derived") and not q.get("derived")):
            by_end[q["end"]] = q
    result = sorted(by_end.values(), key=lambda x: x["end"])
    return result[-limit:]


def _pick_annual(series: list[dict], limit: int = 6) -> list[dict]:
    annuals = [x for x in series if x["days"] >= 300 and x.get("form") == "10-K"]
    annuals.sort(key=lambda x: (x["end"], x.get("filed", "")))
    return annuals[-limit:]


def _match_end(series: list[dict], end: str, tol_days: int = 10):
    if not end:
        return None
    try:
        target = datetime.strptime(end, "%Y-%m-%d")
    except ValueError:
        return None
    best, best_gap = None, None
    for item in series:
        try:
            gap = abs((datetime.strptime(item["end"], "%Y-%m-%d") - target).days)
        except ValueError:
            continue
        if gap <= tol_days and (best_gap is None or gap < best_gap):
            best, best_gap = item, gap
    return best


def _yoy_value(item: dict | None, series: list[dict]):
    if not item:
        return None
    try:
        target = datetime.strptime(item["end"], "%Y-%m-%d")
    except ValueError:
        return None
    best, score = None, None
    for peer in series:
        if peer is item:
            continue
        try:
            gap = (target - datetime.strptime(peer["end"], "%Y-%m-%d")).days
        except ValueError:
            continue
        if 330 <= gap <= 400:
            rank = abs(gap - 365)
            if score is None or rank < score:
                best, score = peer, rank
    return best["val"] if best else None


def _us_financials(info: dict) -> dict:
    ticker = info["symbol"].upper()
    mapping = _sec_ticker_map()
    entry = mapping.get(ticker)
    if not entry:
        raise RuntimeError(f"SEC 未收录 ticker {ticker}，无法获取财报数据")
    cik = entry["cik"]
    facts = _sec_companyfacts(cik)

    rev = _fact_series(facts, ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"])
    net = _fact_series(facts, ["NetIncomeLoss", "ProfitLoss"])
    gross = _fact_series(facts, ["GrossProfit"])
    rev_q, net_q, gross_q = (_quarter_series(x) for x in (rev, net, gross))
    net_ann = _pick_annual(net, 12)

    periods = []
    for item in rev_q:
        end = item["end"]
        d = datetime.strptime(end, "%Y-%m-%d")
        value = item["val"]
        net_item = _match_end(net_q, end)
        gross_item = _match_end(gross_q, end)
        net_value = net_item["val"] if net_item else None
        gross_value = gross_item["val"] if gross_item else None
        prev_rev = _yoy_value(item, rev_q)
        prev_net = _yoy_value(net_item, net_q) if net_item else None
        periods.append({
            "label": f"自然年{d.year}Q{(d.month - 1) // 3 + 1}",
            "report_type": "单季（SEC XBRL）",
            "end": end,
            "notice": item.get("filed"),
            "revenue": value,
            "net_profit": net_value,
            "gross_profit": gross_value,
            "revenue_yoy": round((value / prev_rev - 1) * 100, 2) if prev_rev else None,
            "net_yoy": round((net_value / prev_net - 1) * 100, 2) if net_value is not None and prev_net else None,
            "gross_margin": round(gross_value / value * 100, 2) if gross_value and value else None,
            "net_margin": round(net_value / value * 100, 2) if net_value is not None and value else None,
            "eps": None,
            "currency": "USD",
        })

    annuals, seen_annual = [], set()
    for item in _pick_annual(rev, 12):
        end = item["end"]
        if end in seen_annual:
            continue
        seen_annual.add(end)
        net_item = _match_end(net_ann, end, tol_days=20)
        annuals.append({
            "label": f"年报（截至 {end[:7]}）",
            "end": end,
            "notice": item.get("filed"),
            "revenue": item["val"],
            "net_profit": net_item["val"] if net_item else None,
            "currency": "USD",
        })
    annuals.sort(key=lambda x: x["end"])
    for i in range(1, len(annuals)):
        if annuals[i - 1]["revenue"]:
            annuals[i]["revenue_yoy"] = round((annuals[i]["revenue"] / annuals[i - 1]["revenue"] - 1) * 100, 2)
        if annuals[i - 1]["net_profit"] and annuals[i]["net_profit"]:
            annuals[i]["net_yoy"] = round((annuals[i]["net_profit"] / annuals[i - 1]["net_profit"] - 1) * 100, 2)

    if not periods:
        raise RuntimeError("SEC XBRL 未提供可用的季度财务数据")
    return {
        "basis": "单季口径（SEC XBRL）",
        "unit": "亿美元",
        "scale": 1e8,
        "periods": periods,
        "annuals": annuals,
        "source": "SEC EDGAR XBRL companyfacts（一手来源）",
        "note": "财年口径各异，季度按自然年标注；同比为与去年同季比对。财年 Q4 若未单列，则由年报减前三季推导。",
        "entity": entry.get("title"),
    }


def fetch_financials(info: dict) -> dict:
    if info["market"] == "A":
        return _a_financials(info)
    if info["market"] == "US":
        return _us_financials(info)
    raise RuntimeError(f"{info['market']} 市场财报数据源暂未接入")


# ---------------------------------------------------------------------------
# 公告 / 披露
# ---------------------------------------------------------------------------
IMPORTANT_WORDS = [
    "重大", "重组", "收购", "并购", "业绩预告", "业绩快报", "净利润", "分红", "利润分配", "分配预案",
    "回购", "增持", "减持", "股权激励", "定增", "非公开发行", "中标", "重大合同", "对外投资",
    "立案", "处罚", "风险提示", "停牌", "复牌", "解禁", "关联交易", "担保", "诉讼", "仲裁",
    "退市", "撤销", "变更", "辞任", "控制权", "实际控制人", "要约", "年度报告", "半年度报告",
    "季度报告", "业绩说明会", "主要经营数据", "董事会决议", "股东大会",
]


def _score_importance(title: str, extra: int = 0) -> int:
    score = extra
    for word in IMPORTANT_WORDS:
        if word in title:
            score += 3
    if "公告" in title:
        score += 1
    return score


def _a_announcements(info: dict) -> dict:
    code = info["symbol"]
    url = ("https://np-anotice-stock.eastmoney.com/api/security/ann?sr=-1&page_size=100"
           f"&page_index=1&ann_type=A&client_source=web&stock_list={code}")
    data = http_get(url, timeout=25).json()
    rows = ((data.get("data") or {}).get("list")) or []
    cutoff = (datetime.now() - timedelta(days=30)).date()
    items = []
    for row in rows:
        notice = (row.get("notice_date") or "")[:10]
        try:
            ndate = datetime.strptime(notice, "%Y-%m-%d").date()
        except ValueError:
            continue
        if ndate < cutoff:
            continue
        title = row.get("title_ch") or row.get("title") or ""
        cats = "、".join(c.get("column_name", "") for c in (row.get("columns") or []))
        art = row.get("art_code") or ""
        items.append({
            "date": notice,
            "display_time": (row.get("display_time") or "")[:19],
            "title": title,
            "category": cats,
            "importance": _score_importance(title + cats),
            "url": f"https://data.eastmoney.com/notices/detail/{code}/{art}.html" if art else "",
            "source_tag": "东方财富公告",
        })
    items.sort(key=lambda x: (x["date"], x["importance"]), reverse=True)
    return {
        "items": items[:25],
        "total": len(items),
        "window": "最近 30 天",
        "source": "东方财富公告数据库（原始披露见交易所/巨潮资讯网）",
        "note": "按发布日期倒序，重要事项按关键词加权标注；请以交易所原文为准。",
    }


SEC_FORM_LABELS = {
    "8-K": "重大事件公告", "10-K": "年度报告", "10-K/A": "年度报告修订",
    "10-Q": "季度报告", "10-Q/A": "季度报告修订", "DEF 14A": "股东大会委托书",
    "DEFA14A": "委托书补充材料", "S-3": "增发注册声明", "S-4": "并购注册声明",
    "SC 13D": "权益变动（控制性）", "SC 13G": "权益变动（被动）",
    "424B2": "发行定价文件", "424B3": "发行定价文件", "424B4": "发行定价文件",
    "424B5": "发行定价文件", "4": "内部人交易", "144": "受限股票出售",
    "8-K/A": "重大事件公告修订", "14-12B8": "控制权变动", "25-NSE": "退市通知",
}
SEC_FORM_WEIGHT = {
    "8-K": 95, "8-K/A": 90, "10-K": 90, "10-K/A": 85, "10-Q": 75, "10-Q/A": 70,
    "DEF 14A": 60, "DEFA14A": 55, "S-4": 70, "S-3": 55, "SC 13D": 65, "SC 13G": 45,
    "25-NSE": 80, "14-12B8": 75,
}


def _us_announcements(info: dict) -> dict:
    ticker = info["symbol"].upper()
    entry = _sec_ticker_map().get(ticker)
    if not entry:
        raise RuntimeError(f"SEC 未收录 ticker {ticker}")
    cik = entry["cik"]
    sub = disk_cached(f"sec_sub_{cik}.json", 3600,
                      lambda: http_get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json",
                                       headers={"User-Agent": SEC_UA}, timeout=30).json())
    recent = sub.get("filings", {}).get("recent", {})
    cutoff = (datetime.now().date() - timedelta(days=30)).isoformat()
    items, routine_count = [], 0
    n = len(recent.get("form", []))
    for i in range(n):
        date = recent["filingDate"][i]
        if date < cutoff:
            continue
        form = recent["form"][i]
        if form in ("4", "144", "SC 13G/A"):
            routine_count += 1
            continue
        accn = recent["accessionNumber"][i]
        doc = recent["primaryDocument"][i]
        title = SEC_FORM_LABELS.get(form, form)
        desc = recent.get("primaryDocDescription", [""] * n)[i] or ""
        items.append({
            "date": date,
            "title": f"{form} · {title}" + (f"（{desc}）" if desc and desc.lower() not in title.lower() else ""),
            "category": title,
            "importance": SEC_FORM_WEIGHT.get(form, 20) + _score_importance(desc),
            "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}/{doc}",
            "source_tag": "SEC EDGAR",
        })
    items.sort(key=lambda x: (x["date"], x["importance"]), reverse=True)
    return {
        "items": items[:25],
        "total": len(items),
        "routine_count": routine_count,
        "window": "最近 30 天",
        "source": "SEC EDGAR submissions（一手来源）",
        "note": "按提交日期倒序；已过滤内部人交易等例行表格。中文标题为常见表格类型对照，原文为英文。",
    }


def fetch_announcements(info: dict) -> dict:
    if info["market"] == "A":
        return _a_announcements(info)
    if info["market"] == "US":
        return _us_announcements(info)
    raise RuntimeError(f"{info['market']} 市场披露数据源暂未接入")


# ---------------------------------------------------------------------------
# 要点解读（只做事实归纳，不给买卖建议）
# ---------------------------------------------------------------------------
def _pct(value):
    return "—" if value is None else f"{value:+.2f}%"


def build_highlights(quote: dict | None, fin: dict | None, ann: dict | None) -> list[dict]:
    out = []
    if quote and quote.get("price") is not None:
        range_text = (f"，位于 52 周区间的 {quote['range_position']}% 分位"
                      if quote.get("range_position") is not None else "")
        out.append({
            "tag": "行情",
            "tone": "up" if (quote.get("change_pct") or 0) > 0 else ("down" if (quote.get("change_pct") or 0) < 0 else "flat"),
            "text": f"{quote['name']}（{quote['symbol']}）最新价 {quote['price']:,.2f} {quote['currency']}，"
                    f"涨跌幅 {_pct(quote.get('change_pct'))}（{quote.get('status')}）{range_text}。",
        })
    if fin and fin.get("periods"):
        periods = fin["periods"]
        latest = periods[-1]
        rev_yoy, net_yoy = latest.get("revenue_yoy"), latest.get("net_yoy")
        positive_rev = sum(1 for p in periods if (p.get("revenue_yoy") or 0) > 0)
        text = (f"最新报告期 {latest['label']}（截至 {latest['end']}）：营收同比 {_pct(rev_yoy)}，"
                f"归母净利润同比 {_pct(net_yoy)}。")
        if len(periods) >= 4:
            text += f"近 {min(len(periods), 4)} 期中有 {min(positive_rev, 4)} 期营收同比为正。"
        if latest.get("gross_margin") is not None:
            margins = [p.get("gross_margin") for p in periods[-min(4, len(periods)):] if p.get("gross_margin") is not None]
            if len(margins) >= 2:
                delta = margins[-1] - margins[0]
                text += f" 毛利率最新 {margins[-1]:.2f}%，较 {len(margins)} 期前{delta:+.2f} 个百分点。"
        tone = "up" if (net_yoy or 0) > 0 else ("down" if (net_yoy or 0) < 0 else "flat")
        out.append({"tag": "财报", "tone": tone, "text": text})
    if ann and ann.get("items"):
        items = ann["items"]
        top = items[0]
        cats = {}
        for it in items:
            c = it.get("category")
            if c:
                cats[c] = cats.get(c, 0) + 1
        top_cats = "、".join(f"{k}（{v}条）" for k, v in sorted(cats.items(), key=lambda x: -x[1])[:3])
        out.append({
            "tag": "披露",
            "tone": "flat",
            "text": f"近 30 天共获取 {ann['total']} 条披露记录，最新一条为 {top['date']}《{top['title']}》。"
                    + (f" 较集中的类别：{top_cats}。" if top_cats else ""),
        })
    if not out:
        out.append({"tag": "提示", "tone": "flat", "text": "当前可用数据不足，未能生成要点解读。"})
    return out


def fetch_all(raw: str) -> dict:
    info = detect_market(raw)
    if info.get("error"):
        return {"ok": False, "error": info["error"], "info": info}
    info["name"] = resolve_name(info)
    result = {
        "ok": True,
        "info": {k: info[k] for k in ("input", "market", "symbol", "name")},
        "quote": None, "financials": None, "announcements": None,
        "errors": {}, "highlights": [], "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    tasks = (("quote", fetch_quote), ("financials", fetch_financials),
             ("announcements", fetch_announcements))
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {key: pool.submit(func, info) for key, func in tasks}
        for key, future in futures.items():
            try:
                result[key] = future.result()
            except Exception as exc:  # noqa: BLE001
                result["errors"][key] = str(exc)
    result["highlights"] = build_highlights(result["quote"], result["financials"], result["announcements"])
    return result
