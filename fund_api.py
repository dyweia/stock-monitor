"""
基金数据获取模块
实时估值: 天天基金估值 API（支持盘中估值的基金）
历史净值: 东方财富基金净值 API（所有基金通用）
搜索: 东方财富基金搜索 API

策略:
  开盘时段 → 优先使用盘中估值 (source=estimation)
  收盘后   → 若当日净值已公布, 使用实际净值 (source=today_nav)
             否则继续显示末次估值 (source=estimation)
  无估值基金 → 始终使用历史净值 (source=nav)
"""

import json
import logging
import re
from datetime import datetime

import requests
from urllib3.util.retry import Retry
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://fund.eastmoney.com/",
})
retries = Retry(total=3, backoff_factor=0.3, status_forcelist=[500, 502, 503, 504])
_SESSION.mount("https://", HTTPAdapter(max_retries=retries))
_SESSION.mount("http://", HTTPAdapter(max_retries=retries))

FUND_GZ_URL = "http://fundgz.1234567.com.cn/js/{code}.js"
FUND_NAV_URL = "https://api.fund.eastmoney.com/f10/lsjz"
FUND_SEARCH_URL = "https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx"


def get_fund_data(codes: list[str]) -> dict:
    """
    批量获取基金数据（智能选择数据源）。
    返回: {code: {code, name, dwjz, gsz, gszzl, gztime, jzrq, source}}
      source: "estimation" | "today_nav" | "nav"
    """
    now = datetime.now()
    not_trading = _is_not_trading(now)

    result = {}
    est_codes = []
    fallback_codes = []

    for code in codes:
        data = _fetch_estimation(code)
        if data:
            result[code] = data
            est_codes.append(code)
        else:
            fallback_codes.append(code)

    nav_codes = list(fallback_codes)
    if not_trading:
        nav_codes += est_codes

    if nav_codes:
        nav_data = _fetch_nav_batch(nav_codes)
        for code, nav in nav_data.items():
            nav_date = nav.get("gztime", "")
            if code in est_codes:
                est_target = result[code].get("gztime", "")[:10]
                if nav_date and est_target and nav_date >= est_target:
                    nav["name"] = result[code].get("name", "") or nav.get("name", "")
                    nav["source"] = "today_nav"
                    result[code] = nav
            else:
                result[code] = nav

    return result


get_fund_estimations = get_fund_data


def _fetch_estimation(code: str) -> dict | None:
    """从天天基金获取盘中估值"""
    try:
        resp = _SESSION.get(FUND_GZ_URL.format(code=code), timeout=8)
        resp.encoding = "utf-8"
        text = resp.text
        if "jsonpgz(" not in text:
            return None
        js = text[text.index("(") + 1:text.rindex(")")]
        if not js.strip():
            return None
        data = json.loads(js)
        gsz = _f(data.get("gsz"))
        if not gsz:
            return None
        return {
            "code": data.get("fundcode", code),
            "name": data.get("name", ""),
            "dwjz": _f(data.get("dwjz")),
            "gsz": gsz,
            "gszzl": _f(data.get("gszzl")),
            "gztime": data.get("gztime", ""),
            "jzrq": data.get("jzrq", ""),
            "source": "estimation",
        }
    except Exception as e:
        logger.debug("天天基金估值不可用 %s: %s", code, e)
        return None


def _fetch_nav_batch(codes: list[str]) -> dict:
    """从东方财富获取最近历史净值（适用于无盘中估值的基金）"""
    result = {}
    for code in codes:
        try:
            resp = _SESSION.get(FUND_NAV_URL, params={
                "fundCode": code,
                "pageIndex": "1",
                "pageSize": "2",
            }, headers={"Referer": "https://fundf10.eastmoney.com/"}, timeout=10)
            data = resp.json()
            nav_list = data.get("Data", {}).get("LSJZList", [])
            if not nav_list:
                continue

            latest = nav_list[0]
            prev = nav_list[1] if len(nav_list) > 1 else {}

            latest_nav = _f(latest.get("DWJZ"))
            prev_nav = _f(prev.get("DWJZ")) if prev else 0
            change_pct = _f(latest.get("JZZZL"))

            fund_name = data.get("Data", {}).get("FundType", "")

            result[code] = {
                "code": code,
                "name": "",
                "dwjz": prev_nav,
                "gsz": latest_nav,
                "gszzl": change_pct,
                "gztime": latest.get("FSRQ", ""),
                "jzrq": prev.get("FSRQ", "") if prev else "",
                "source": "nav",
            }
        except Exception as e:
            logger.error("获取基金 %s 历史净值失败: %s", code, e)
    return result


def search_fund(keyword: str, limit: int = 10) -> list[dict]:
    """搜索基金，返回 [{code, name, type}]"""
    try:
        resp = _SESSION.get(FUND_SEARCH_URL, params={
            "m": "1",
            "key": keyword,
            "pageindex": "1",
            "pagesize": str(limit),
        }, timeout=10)
        data = resp.json()
        results = []
        for d in data.get("Datas", []):
            ftype = ""
            base = d.get("FundBaseInfo")
            if base:
                ftype = base.get("FTYPE", "")
            results.append({
                "code": d.get("CODE", ""),
                "name": d.get("NAME", ""),
                "type": ftype,
            })
        return results[:limit]
    except Exception as e:
        logger.error("搜索基金失败: %s", e)
        return []


def _is_not_trading(now: datetime | None = None) -> bool:
    """判断当前是否处于非交易时段（开盘前、收盘后、周末）"""
    if now is None:
        now = datetime.now()
    if now.weekday() >= 5:
        return True
    t = now.hour * 100 + now.minute
    return not (925 <= t <= 1500)


def _f(val) -> float:
    try:
        if val is None or val == "" or val == "-":
            return 0.0
        return float(val)
    except (TypeError, ValueError):
        return 0.0
