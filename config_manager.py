"""
配置管理模块
持久化到 JSON 文件，支持监控股票列表、报警阈值、推送渠道配置
"""

import json
import logging
import os
from copy import deepcopy
from threading import Lock

logger = logging.getLogger(__name__)

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

DEFAULT_CONFIG = {
    "monitor": {
        "interval_seconds": 15,
        "trading_hours_only": True,
        "fund_close_push": True,
    },
    "watchlist": [],
    "fundlist": [],
    "notification": {
        "desktop_enabled": True,
        "cooldown_minutes": 5,
        "email": {
            "enabled": False,
            "smtp_host": "",
            "smtp_port": 465,
            "username": "",
            "password": "",
            "receiver": "",
            "use_ssl": True,
        },
        "pushplus": {
            "enabled": False,
            "token": "",
        },
        "serverchan": {
            "enabled": False,
            "send_key": "",
        },
    },
}

# watchlist item schema:
# {
#     "symbol": "sh600519",
#     "name": "贵州茅台",
#     "rise_threshold": 3.0,     涨幅报警 %
#     "fall_threshold": -3.0,    跌幅报警 %
#     "price_upper": 0,          价格上限（0 = 不启用）
#     "price_lower": 0,          价格下限（0 = 不启用）
#     "enabled": True,
# }


class ConfigManager:
    def __init__(self, config_file: str = CONFIG_FILE):
        self._file = config_file
        self._lock = Lock()
        self._config = deepcopy(DEFAULT_CONFIG)
        self._load()

    def _load(self):
        if os.path.exists(self._file):
            try:
                with open(self._file, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                self._merge(self._config, saved)
                logger.info("配置已加载: %s", self._file)
            except Exception as e:
                logger.error("加载配置失败，使用默认配置: %s", e)
        else:
            self._save()

    def _merge(self, base: dict, override: dict):
        for k, v in override.items():
            if k in base and isinstance(base[k], dict) and isinstance(v, dict):
                self._merge(base[k], v)
            else:
                base[k] = v

    def _save(self):
        try:
            with open(self._file, "w", encoding="utf-8") as f:
                json.dump(self._config, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error("保存配置失败: %s", e)

    @property
    def config(self) -> dict:
        with self._lock:
            return deepcopy(self._config)

    def get(self, *keys, default=None):
        with self._lock:
            obj = self._config
            for k in keys:
                if isinstance(obj, dict) and k in obj:
                    obj = obj[k]
                else:
                    return default
            return deepcopy(obj)

    def set(self, value, *keys):
        with self._lock:
            obj = self._config
            for k in keys[:-1]:
                obj = obj.setdefault(k, {})
            obj[keys[-1]] = value
            self._save()

    def get_watchlist(self) -> list[dict]:
        return self.get("watchlist", default=[])

    def add_stock(self, symbol: str, name: str,
                  rise_threshold: float = 5.0, fall_threshold: float = -5.0,
                  price_upper: float = 0, price_lower: float = 0) -> bool:
        with self._lock:
            wl = self._config["watchlist"]
            for item in wl:
                if item["symbol"] == symbol:
                    return False
            wl.append({
                "symbol": symbol,
                "name": name,
                "rise_threshold": rise_threshold,
                "fall_threshold": fall_threshold,
                "price_upper": price_upper,
                "price_lower": price_lower,
                "enabled": True,
            })
            self._save()
            return True

    def remove_stock(self, symbol: str) -> bool:
        with self._lock:
            wl = self._config["watchlist"]
            before = len(wl)
            self._config["watchlist"] = [s for s in wl if s["symbol"] != symbol]
            if len(self._config["watchlist"]) < before:
                self._save()
                return True
            return False

    def update_stock(self, symbol: str, **kwargs) -> bool:
        with self._lock:
            for item in self._config["watchlist"]:
                if item["symbol"] == symbol:
                    for k, v in kwargs.items():
                        if k in item:
                            item[k] = v
                    self._save()
                    return True
            return False

    # ─── 基金持仓管理 ─────────────────────────────

    def get_fundlist(self) -> list[dict]:
        return self.get("fundlist", default=[])

    def add_fund(self, code: str, name: str,
                 shares: float = 0, cost_nav: float = 0) -> bool:
        """添加基金。shares=持有份额，cost_nav=成本净值"""
        with self._lock:
            fl = self._config.setdefault("fundlist", [])
            for item in fl:
                if item["code"] == code:
                    return False
            fl.append({
                "code": code,
                "name": name,
                "shares": shares,
                "cost_nav": cost_nav,
                "enabled": True,
            })
            self._save()
            return True

    def remove_fund(self, code: str) -> bool:
        with self._lock:
            fl = self._config.setdefault("fundlist", [])
            before = len(fl)
            self._config["fundlist"] = [f for f in fl if f["code"] != code]
            if len(self._config["fundlist"]) < before:
                self._save()
                return True
            return False

    def update_fund(self, code: str, **kwargs) -> bool:
        with self._lock:
            for item in self._config.setdefault("fundlist", []):
                if item["code"] == code:
                    allowed = {"shares", "cost_nav", "name", "enabled"}
                    for k, v in kwargs.items():
                        if k in allowed:
                            item[k] = v
                    self._save()
                    return True
            return False

    # ─── 通知设置 ────────────────────────────────

    def get_notification_config(self) -> dict:
        return self.get("notification", default={})

    def update_notification(self, data: dict):
        with self._lock:
            self._merge(self._config["notification"], data)
            self._save()

    def get_monitor_config(self) -> dict:
        return self.get("monitor", default={})

    def update_monitor(self, data: dict):
        with self._lock:
            self._merge(self._config["monitor"], data)
            self._save()
