"""
股票行情数据获取模块
行情数据: 腾讯财经 API（一次返回全部字段，包括换手率、市盈率等）
搜索: 东方财富 API
"""

import logging
import re
import requests
from urllib3.util.retry import Retry
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
})
retries = Retry(total=3, backoff_factor=0.3, status_forcelist=[500, 502, 503, 504])
_SESSION.mount("https://", HTTPAdapter(max_retries=retries))
_SESSION.mount("http://", HTTPAdapter(max_retries=retries))

SEARCH_URL = "https://searchapi.eastmoney.com/api/suggest/get"
TENCENT_HQ_URL = "http://qt.gtimg.cn/q="
KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"

# 三板/NEEQ 股票代码前缀（400xxx, 420xxx, 430xxx, 8xxxxx）
_NEEQ_CODE_PREFIXES = ("400", "420", "430", "8")


def _is_neeq(code: str) -> bool:
    """判断是否为三板股票"""
    pure = code[2:] if len(code) > 2 and code[:2].lower() in ("sh", "sz", "bj", "nq") else code
    return pure.startswith(_NEEQ_CODE_PREFIXES)


def _to_tencent_code(symbol: str) -> str:
    """将统一 symbol 转为腾讯 API 代码。三板股票用 nq 前缀。"""
    if _is_neeq(symbol):
        pure = symbol[2:] if symbol[:2].lower() in ("sh", "sz", "bj", "nq") else symbol
        return f"nq{pure}"
    return symbol


def _tencent_code_to_symbol(tc_code: str, original_symbols: list[str]) -> str | None:
    """将腾讯返回的代码映射回原始 symbol"""
    if tc_code in original_symbols:
        return tc_code
    pure = tc_code[2:] if len(tc_code) > 2 else tc_code
    for sym in original_symbols:
        sym_pure = sym[2:] if len(sym) > 2 and sym[:2].lower() in ("sh", "sz", "bj", "nq") else sym
        if sym_pure == pure:
            return sym
    return None


def get_realtime_quotes(symbols: list[str]) -> dict:
    """
    批量获取股票实时行情（腾讯财经 API）。
    symbols: ["sh600519", "sz000858", "sz400236"]
    自动识别三板股票并使用 nq 前缀。
    """
    if not symbols:
        return {}

    try:
        tencent_codes = [_to_tencent_code(s) for s in symbols]
        codes = ",".join(tencent_codes)
        resp = _SESSION.get(TENCENT_HQ_URL + codes, timeout=10)
        resp.encoding = "gbk"
        raw = _parse_tencent_response(resp.text)

        result = {}
        for tc_key, data in raw.items():
            orig = _tencent_code_to_symbol(tc_key, symbols)
            if orig:
                result[orig] = data
            else:
                result[tc_key] = data
        return result
    except Exception as e:
        logger.error("获取实时行情失败: %s", e)
        return {}


def _parse_tencent_response(text: str) -> dict:
    """
    解析腾讯行情数据。
    格式: v_sh600519="市场~名称~代码~当前价~昨收~今开~成交量~...";
    字段索引:
      [1]name [2]code [3]price [4]prev_close [5]open
      [6]volume(手) [31]change_amt [32]change_pct [33]high [34]low
      [36]volume(手) [37]amount(万) [38]turnover_rate [39]pe_ratio
      [43]amplitude [44]total_mv(亿) [45]float_mv(亿) [46]pb_ratio
    """
    result = {}
    pattern = re.compile(r'v_(\w+)="([^"]*)"')
    for match in pattern.finditer(text):
        sym = match.group(1)
        raw = match.group(2)
        fields = raw.split("~")
        if len(fields) < 40 or not fields[1]:
            continue

        name = fields[1]
        code = fields[2]
        price = _f(fields[3])
        prev_close = _f(fields[4])
        today_open = _f(fields[5])
        high = _f(fields[33])
        low = _f(fields[34])
        change_pct = _f(fields[32])
        change_amount = _f(fields[31])
        volume = _f(fields[6])
        amount_wan = _f(fields[37])
        turnover_rate = _f(fields[38])
        pe_ratio = _f(fields[39])
        amplitude = _f(fields[43]) if len(fields) > 43 else 0.0
        total_mv = _f(fields[44]) if len(fields) > 44 else 0.0
        float_mv = _f(fields[45]) if len(fields) > 45 else 0.0
        pb_ratio = _f(fields[46]) if len(fields) > 46 else 0.0

        result[sym] = {
            "code": code,
            "name": name,
            "price": price,
            "change_pct": change_pct,
            "change_amount": change_amount,
            "open": today_open,
            "high": high,
            "low": low,
            "prev_close": prev_close,
            "volume": volume,
            "amount": amount_wan * 10000,
            "turnover_rate": turnover_rate,
            "pe_ratio": pe_ratio,
            "pb_ratio": pb_ratio,
            "amplitude": amplitude,
            "total_mv": total_mv,
            "float_mv": float_mv,
            "date": fields[30][:8] if len(fields) > 30 and len(fields[30]) >= 8 else "",
            "time": "",
        }
        if len(fields) > 30 and len(fields[30]) >= 14:
            d = fields[30]
            result[sym]["date"] = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
            result[sym]["time"] = f"{d[8:10]}:{d[10:12]}:{d[12:14]}"

    return result


def search_stock(keyword: str, limit: int = 10) -> list[dict]:
    """搜索股票（代码或名称），附带实时价格"""
    try:
        resp = _SESSION.get(SEARCH_URL, params={
            "input": keyword,
            "type": "14",
            "token": "D43BF722C8E33BDC906FB84D85E326E8",
            "count": str(limit),
        }, timeout=10)
        data = resp.json()
        items = data.get("QuotationCodeTable", {}).get("Data", [])
        if not items:
            return []

        results = []
        tencent_codes = []
        for item in items:
            code = item.get("Code", "")
            name = item.get("Name", "")
            quote_id = item.get("QuoteID", "")
            market_num = quote_id.split(".")[0] if "." in quote_id else "0"
            market = "sh" if market_num == "1" else "sz"
            symbol = f"{market}{code}"
            results.append({
                "code": code,
                "name": name,
                "market": market,
                "symbol": symbol,
                "price": 0.0,
                "change_pct": 0.0,
            })
            tencent_codes.append(symbol)

        if tencent_codes:
            quotes = get_realtime_quotes(tencent_codes)
            for r in results:
                q = quotes.get(r["symbol"])
                if q:
                    r["price"] = q["price"]
                    r["change_pct"] = q["change_pct"]
                    if q.get("name"):
                        r["name"] = q["name"]

        return results
    except Exception as e:
        logger.error("搜索股票失败: %s", e)
        return []


def get_stock_kline(symbol: str, period: str = "daily", count: int = 60) -> list[dict]:
    """获取股票K线数据"""
    secid = _symbol_to_secid(symbol)
    klt_map = {"daily": "101", "weekly": "102", "monthly": "103"}
    try:
        resp = _SESSION.get(KLINE_URL, params={
            "secid": secid,
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56",
            "klt": klt_map.get(period, "101"),
            "fqt": "1",
            "lmt": str(count),
            "end": "20500101",
        }, timeout=10)
        data = resp.json()
        klines = data.get("data", {}).get("klines", [])
        result = []
        for line in klines:
            parts = line.split(",")
            if len(parts) >= 6:
                result.append({
                    "date": parts[0],
                    "open": float(parts[1]),
                    "close": float(parts[2]),
                    "high": float(parts[3]),
                    "low": float(parts[4]),
                })
        return result
    except Exception as e:
        logger.error("获取K线数据失败 %s: %s", symbol, e)
        return []


def _symbol_to_secid(symbol: str) -> str:
    prefix = symbol[:2].lower()
    code = symbol[2:]
    if prefix == "sh":
        return f"1.{code}"
    return f"0.{code}"


def _f(val) -> float:
    try:
        if val is None or val == "" or val == "-":
            return 0.0
        return float(val)
    except (TypeError, ValueError):
        return 0.0
