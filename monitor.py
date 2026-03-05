"""
监控引擎
股票: 定时拉取行情 -> 检查报警 -> 推送通知
基金: 定时拉取估值 -> 收盘后推送每日估值收益汇总
"""

import logging
from datetime import datetime, timedelta
from threading import Lock

from stock_api import get_realtime_quotes
from fund_api import get_fund_estimations
from notifier import NotificationManager
from config_manager import ConfigManager

logger = logging.getLogger(__name__)


class StockMonitor:
    def __init__(self, config_mgr: ConfigManager):
        self.config_mgr = config_mgr
        self._notifier = NotificationManager(config_mgr.get_notification_config())
        self._last_alert: dict[str, datetime] = {}
        self._latest_quotes: dict[str, dict] = {}
        self._latest_fund_est: dict[str, dict] = {}
        self._alert_history: list[dict] = []
        self._fund_pushed_date: str = ""
        self._lock = Lock()
        self._running = False
        self._max_history = 200

    @property
    def running(self) -> bool:
        return self._running

    @running.setter
    def running(self, val: bool):
        self._running = val

    # ─── 股票行情 ───────────────────────────────

    def get_latest_quotes(self) -> dict:
        with self._lock:
            return dict(self._latest_quotes)

    def fetch_quotes_now(self) -> dict:
        """主动拉取行情（不受监控状态和交易时段限制）"""
        watchlist = self.config_mgr.get_watchlist()
        if not watchlist:
            return {}
        symbols = [s["symbol"] for s in watchlist]
        quotes = get_realtime_quotes(symbols)
        if quotes:
            with self._lock:
                self._latest_quotes.update(quotes)
        return quotes

    # ─── 基金估值 ───────────────────────────────

    def get_latest_fund_est(self) -> dict:
        with self._lock:
            return dict(self._latest_fund_est)

    def fetch_fund_est_now(self) -> dict:
        """主动拉取基金估值"""
        fundlist = self.config_mgr.get_fundlist()
        if not fundlist:
            return {}
        codes = [f["code"] for f in fundlist if f.get("enabled", True)]
        if not codes:
            return {}
        est = get_fund_estimations(codes)
        if est:
            with self._lock:
                self._latest_fund_est.update(est)
        return est

    def calc_fund_portfolio(self) -> dict:
        """计算基金持仓收益汇总"""
        fundlist = self.config_mgr.get_fundlist()
        est_data = self.get_latest_fund_est()

        items = []
        total_cost = 0.0
        total_value = 0.0
        total_today_profit = 0.0

        for f in fundlist:
            if not f.get("enabled", True):
                continue
            code = f["code"]
            shares = f.get("shares", 0)
            cost_nav = f.get("cost_nav", 0)
            e = est_data.get(code, {})
            gsz = e.get("gsz", 0)
            dwjz = e.get("dwjz", 0)
            gszzl = e.get("gszzl", 0)

            hold_value = shares * gsz if gsz else 0
            hold_cost = shares * cost_nav if cost_nav else 0
            total_profit = hold_value - hold_cost if (hold_value and hold_cost) else 0
            today_profit = shares * (gsz - dwjz) if (gsz and dwjz and shares) else 0
            profit_rate = (total_profit / hold_cost * 100) if hold_cost else 0

            source = e.get("source", "estimation")
            display_name = e.get("name") or f.get("name", "")
            items.append({
                "code": code,
                "name": display_name,
                "shares": shares,
                "cost_nav": cost_nav,
                "dwjz": dwjz,
                "gsz": gsz,
                "gszzl": gszzl,
                "gztime": e.get("gztime", ""),
                "jzrq": e.get("jzrq", ""),
                "source": source,
                "hold_value": round(hold_value, 2),
                "hold_cost": round(hold_cost, 2),
                "total_profit": round(total_profit, 2),
                "today_profit": round(today_profit, 2),
                "profit_rate": round(profit_rate, 2),
            })

            total_cost += hold_cost
            total_value += hold_value
            total_today_profit += today_profit

        return {
            "items": items,
            "total_cost": round(total_cost, 2),
            "total_value": round(total_value, 2),
            "total_profit": round(total_value - total_cost, 2),
            "total_profit_rate": round((total_value - total_cost) / total_cost * 100, 2) if total_cost else 0,
            "total_today_profit": round(total_today_profit, 2),
        }

    # ─── 报警历史 ───────────────────────────────

    def get_alert_history(self) -> list[dict]:
        with self._lock:
            return list(self._alert_history)

    def clear_alert_history(self):
        with self._lock:
            self._alert_history.clear()

    def reload_notifier(self):
        self._notifier.reload(self.config_mgr.get_notification_config())

    # ─── 定时任务 ───────────────────────────────

    def tick(self):
        """股票监控周期"""
        if not self._running:
            return

        mon_cfg = self.config_mgr.get_monitor_config()
        if mon_cfg.get("trading_hours_only", True) and not self._is_trading_time():
            return

        watchlist = self.config_mgr.get_watchlist()
        if not watchlist:
            return

        enabled = [s for s in watchlist if s.get("enabled", True)]
        if not enabled:
            return

        symbols = [s["symbol"] for s in enabled]
        quotes = get_realtime_quotes(symbols)

        with self._lock:
            self._latest_quotes.update(quotes)

        cooldown = self.config_mgr.get_notification_config().get("cooldown_minutes", 5)
        now = datetime.now()

        for stock_cfg in enabled:
            sym = stock_cfg["symbol"]
            q = quotes.get(sym)
            if not q:
                continue

            alerts = self._check_alerts(stock_cfg, q)
            if not alerts:
                continue

            last = self._last_alert.get(sym)
            if last and (now - last) < timedelta(minutes=cooldown):
                continue

            self._last_alert[sym] = now
            title = f"⚠️ {q['name']}({q['code']}) 行情预警"
            lines = [
                f"股票: {q['name']} ({q['code']})",
                f"当前价: {q['price']:.2f}",
                f"涨跌幅: {q['change_pct']:+.2f}%",
                f"今开: {q['open']:.2f}  最高: {q['high']:.2f}  最低: {q['low']:.2f}",
                "",
                "触发条件:",
            ]
            for a in alerts:
                lines.append(f"  · {a}")
            lines.append(f"\n时间: {now.strftime('%Y-%m-%d %H:%M:%S')}")
            message = "\n".join(lines)

            with self._lock:
                self._alert_history.insert(0, {
                    "time": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "symbol": sym,
                    "name": q["name"],
                    "price": q["price"],
                    "change_pct": q["change_pct"],
                    "alerts": alerts,
                })
                if len(self._alert_history) > self._max_history:
                    self._alert_history = self._alert_history[:self._max_history]

            self._notifier.notify(title, message)
            logger.info("已触发报警: %s %s", sym, alerts)

    def fund_tick(self):
        """基金估值定时刷新 + 收盘后推送"""
        fundlist = self.config_mgr.get_fundlist()
        if not fundlist:
            return

        enabled = [f for f in fundlist if f.get("enabled", True)]
        if not enabled:
            return

        codes = [f["code"] for f in enabled]
        est = get_fund_estimations(codes)
        if est:
            with self._lock:
                self._latest_fund_est.update(est)

        mon_cfg = self.config_mgr.get_monitor_config()
        if not mon_cfg.get("fund_close_push", True):
            return
        if not self._running:
            return

        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        t = now.hour * 100 + now.minute

        if now.weekday() < 5 and 1501 <= t <= 1530 and self._fund_pushed_date != today_str:
            self._fund_pushed_date = today_str
            self._push_fund_daily_summary(est, enabled)

    def _push_fund_daily_summary(self, est: dict, fundlist: list[dict]):
        """收盘后推送基金收益汇总"""
        now = datetime.now()
        has_nav = any(e.get("source") == "today_nav" for e in est.values())
        tag = "净值" if has_nav else "估值"
        lines = [f"📅 {now.strftime('%Y-%m-%d')} 基金{tag}日报\n"]
        total_today_profit = 0.0
        total_value = 0.0
        total_cost = 0.0

        for f in fundlist:
            code = f["code"]
            shares = f.get("shares", 0)
            cost_nav = f.get("cost_nav", 0)
            e = est.get(code, {})
            name = e.get("name", f.get("name", ""))
            gsz = e.get("gsz", 0)
            dwjz = e.get("dwjz", 0)
            gszzl = e.get("gszzl", 0)
            source = e.get("source", "estimation")

            today_profit = shares * (gsz - dwjz) if (gsz and dwjz and shares) else 0
            hold_value = shares * gsz if gsz else 0
            hold_cost = shares * cost_nav if cost_nav else 0
            total_profit = hold_value - hold_cost

            total_today_profit += today_profit
            total_value += hold_value
            total_cost += hold_cost

            pct_str = f"{gszzl:+.2f}%" if gszzl else "--"
            src_tag = {"today_nav": "净值", "estimation": "估值", "nav": "净值"}.get(source, "估值")
            lines.append(f"📊 {name}({code})")
            lines.append(f"   {src_tag}: {gsz:.4f}  涨跌: {pct_str}")
            if shares:
                profit_tag = "当日盈亏" if source == "today_nav" else "今日预估"
                lines.append(f"   持有: {shares:.2f}份  {profit_tag}: {today_profit:+.2f}元")
                if hold_cost:
                    lines.append(f"   持仓市值: {hold_value:.2f}元  累计盈亏: {total_profit:+.2f}元")
            lines.append("")

        total_profit_all = total_value - total_cost
        today_tag = "当日收益" if has_nav else "预估收益"
        lines.append("─" * 28)
        lines.append(f"💰 今日{today_tag}: {total_today_profit:+.2f} 元")
        if total_cost:
            rate = total_profit_all / total_cost * 100
            lines.append(f"💼 持仓总市值: {total_value:.2f} 元")
            lines.append(f"📈 累计总盈亏: {total_profit_all:+.2f} 元 ({rate:+.2f}%)")

        title = f"💰 基金日报 今日{today_tag}{total_today_profit:+.2f}元"
        message = "\n".join(lines)
        self._notifier.notify(title, message)
        logger.info("基金收盘日报已推送(%s)，收益: %+.2f", tag, total_today_profit)

    def _check_alerts(self, cfg: dict, quote: dict) -> list[str]:
        alerts = []
        pct = quote.get("change_pct", 0)
        price = quote.get("price", 0)

        rise = cfg.get("rise_threshold", 0)
        if rise and pct >= rise:
            alerts.append(f"涨幅 {pct:+.2f}% ≥ 阈值 {rise:+.2f}%")

        fall = cfg.get("fall_threshold", 0)
        if fall and pct <= fall:
            alerts.append(f"跌幅 {pct:+.2f}% ≤ 阈值 {fall:+.2f}%")

        upper = cfg.get("price_upper", 0)
        if upper and price >= upper:
            alerts.append(f"价格 {price:.2f} ≥ 上限 {upper:.2f}")

        lower = cfg.get("price_lower", 0)
        if lower and price <= lower:
            alerts.append(f"价格 {price:.2f} ≤ 下限 {lower:.2f}")

        return alerts

    @staticmethod
    def _is_trading_time() -> bool:
        now = datetime.now()
        if now.weekday() >= 5:
            return False
        t = now.hour * 100 + now.minute
        return (925 <= t <= 1131) or (1255 <= t <= 1501)
