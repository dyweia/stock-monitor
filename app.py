"""
个人股票基金持仓监控 - Web 应用
Flask 后端 + 内嵌前端 UI
"""

import logging
import sys
import webbrowser
from threading import Timer

from flask import Flask, jsonify, request, Response
from apscheduler.schedulers.background import BackgroundScheduler

from config_manager import ConfigManager
from monitor import StockMonitor
from stock_api import search_stock, get_stock_kline, get_realtime_quotes
from fund_api import search_fund

if sys.platform == "win32":
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if sys.stderr and hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

app = Flask(__name__)
cfg_mgr = ConfigManager()
monitor = StockMonitor(cfg_mgr)
scheduler = BackgroundScheduler(daemon=True)


# ─── API 路由 ────────────────────────────────────────────

@app.route("/api/watchlist", methods=["GET"])
def api_get_watchlist():
    return jsonify(cfg_mgr.get_watchlist())


@app.route("/api/watchlist", methods=["POST"])
def api_add_stock():
    data = request.json or {}
    symbol = data.get("symbol", "").strip()
    name = data.get("name", "").strip()
    if not symbol:
        return jsonify({"error": "缺少 symbol"}), 400
    ok = cfg_mgr.add_stock(
        symbol=symbol,
        name=name,
        rise_threshold=float(data.get("rise_threshold", 5.0)),
        fall_threshold=float(data.get("fall_threshold", -5.0)),
        price_upper=float(data.get("price_upper", 0)),
        price_lower=float(data.get("price_lower", 0)),
    )
    if not ok:
        return jsonify({"error": "该股票已在监控列表中"}), 409
    try:
        q = get_realtime_quotes([symbol])
        if q:
            with monitor._lock:
                monitor._latest_quotes.update(q)
    except Exception:
        pass
    return jsonify({"ok": True})


@app.route("/api/watchlist/<symbol>", methods=["DELETE"])
def api_remove_stock(symbol):
    cfg_mgr.remove_stock(symbol)
    return jsonify({"ok": True})


@app.route("/api/watchlist/<symbol>", methods=["PUT"])
def api_update_stock(symbol):
    data = request.json or {}
    allowed = {"rise_threshold", "fall_threshold", "price_upper", "price_lower", "enabled"}
    updates = {}
    for k, v in data.items():
        if k in allowed:
            if k == "enabled":
                updates[k] = bool(v)
            else:
                updates[k] = float(v)
    cfg_mgr.update_stock(symbol, **updates)
    return jsonify({"ok": True})


@app.route("/api/quotes", methods=["GET"])
def api_get_quotes():
    quotes = monitor.fetch_quotes_now()
    if not quotes:
        quotes = monitor.get_latest_quotes()
    return jsonify(quotes)


@app.route("/api/search", methods=["GET"])
def api_search():
    keyword = request.args.get("q", "").strip()
    if not keyword:
        return jsonify([])
    return jsonify(search_stock(keyword, limit=10))


@app.route("/api/kline/<symbol>", methods=["GET"])
def api_kline(symbol):
    count = int(request.args.get("count", 60))
    data = get_stock_kline(symbol, count=count)
    return jsonify(data)


@app.route("/api/alerts", methods=["GET"])
def api_get_alerts():
    return jsonify(monitor.get_alert_history())


@app.route("/api/alerts", methods=["DELETE"])
def api_clear_alerts():
    monitor.clear_alert_history()
    return jsonify({"ok": True})


@app.route("/api/monitor/status", methods=["GET"])
def api_monitor_status():
    return jsonify({
        "running": monitor.running,
        "interval": cfg_mgr.get_monitor_config().get("interval_seconds", 15),
        "trading_hours_only": cfg_mgr.get_monitor_config().get("trading_hours_only", True),
    })


@app.route("/api/monitor/start", methods=["POST"])
def api_monitor_start():
    monitor.running = True
    _reschedule()
    return jsonify({"ok": True, "running": True})


@app.route("/api/monitor/stop", methods=["POST"])
def api_monitor_stop():
    monitor.running = False
    return jsonify({"ok": True, "running": False})


@app.route("/api/monitor/config", methods=["PUT"])
def api_update_monitor_config():
    data = request.json or {}
    cfg_mgr.update_monitor(data)
    _reschedule()
    return jsonify({"ok": True})


@app.route("/api/notification", methods=["GET"])
def api_get_notification():
    return jsonify(cfg_mgr.get_notification_config())


@app.route("/api/notification", methods=["PUT"])
def api_update_notification():
    data = request.json or {}
    cfg_mgr.update_notification(data)
    monitor.reload_notifier()
    return jsonify({"ok": True})


@app.route("/api/notification/test", methods=["POST"])
def api_test_notification():
    results = monitor._notifier.notify(
        "🔔 测试通知",
        "这是一条来自个人持仓监控系统的测试通知。\n如果您收到此消息，说明推送渠道配置正确！"
    )
    return jsonify({"results": {k: v for k, v in results.items()}})


# ─── 基金 API 路由 ────────────────────────────────────────

@app.route("/api/fundlist", methods=["GET"])
def api_get_fundlist():
    return jsonify(cfg_mgr.get_fundlist())


@app.route("/api/fundlist", methods=["POST"])
def api_add_fund():
    data = request.json or {}
    code = data.get("code", "").strip()
    name = data.get("name", "").strip()
    if not code:
        return jsonify({"error": "缺少 code"}), 400
    ok = cfg_mgr.add_fund(
        code=code,
        name=name,
        shares=float(data.get("shares", 0)),
        cost_nav=float(data.get("cost_nav", 0)),
    )
    if not ok:
        return jsonify({"error": "该基金已在列表中"}), 409
    return jsonify({"ok": True})


@app.route("/api/fundlist/<code>", methods=["DELETE"])
def api_remove_fund(code):
    cfg_mgr.remove_fund(code)
    return jsonify({"ok": True})


@app.route("/api/fundlist/<code>", methods=["PUT"])
def api_update_fund(code):
    data = request.json or {}
    updates = {}
    for k in ("shares", "cost_nav"):
        if k in data:
            updates[k] = float(data[k])
    if "enabled" in data:
        updates["enabled"] = bool(data["enabled"])
    if "name" in data:
        updates["name"] = data["name"]
    cfg_mgr.update_fund(code, **updates)
    return jsonify({"ok": True})


@app.route("/api/fund/estimations", methods=["GET"])
def api_fund_estimations():
    est = monitor.fetch_fund_est_now()
    if not est:
        est = monitor.get_latest_fund_est()
    return jsonify(est)


@app.route("/api/fund/portfolio", methods=["GET"])
def api_fund_portfolio():
    monitor.fetch_fund_est_now()
    return jsonify(monitor.calc_fund_portfolio())


@app.route("/api/fund/search", methods=["GET"])
def api_fund_search():
    keyword = request.args.get("q", "").strip()
    if not keyword:
        return jsonify([])
    return jsonify(search_fund(keyword, limit=10))


@app.route("/api/fund/push_daily", methods=["POST"])
def api_fund_push_daily():
    """手动触发基金日报推送"""
    est = monitor.fetch_fund_est_now()
    fundlist = cfg_mgr.get_fundlist()
    enabled = [f for f in fundlist if f.get("enabled", True)]
    if not enabled:
        return jsonify({"error": "无基金持仓"}), 400
    monitor._push_fund_daily_summary(est, enabled)
    return jsonify({"ok": True})


def _reschedule():
    for job_id in ("stock_monitor_tick", "fund_monitor_tick"):
        try:
            scheduler.remove_job(job_id)
        except Exception:
            pass
    interval = cfg_mgr.get_monitor_config().get("interval_seconds", 15)
    scheduler.add_job(monitor.tick, "interval", seconds=interval,
                      id="stock_monitor_tick", replace_existing=True)
    scheduler.add_job(monitor.fund_tick, "interval", seconds=max(interval, 30),
                      id="fund_monitor_tick", replace_existing=True)


# ─── 前端页面 ────────────────────────────────────────────

@app.route("/")
def index():
    return Response(HTML_PAGE, mimetype="text/html")


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>个人股票基金持仓监控</title>
<style>
:root {
  --bg: #0f0f1a;
  --card: #1a1a2e;
  --card2: #16213e;
  --accent: #e94560;
  --accent2: #0f3460;
  --green: #00c853;
  --red: #ff1744;
  --gold: #f5a623;
  --text: #e0e0e0;
  --text2: #8892a4;
  --border: #2a2a4a;
  --radius: 12px;
}
* { margin:0; padding:0; box-sizing:border-box; }
body {
  font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif;
  background: var(--bg);
  color: var(--text);
  min-height: 100vh;
}
.header {
  background: linear-gradient(135deg, var(--card) 0%, var(--accent2) 100%);
  padding: 20px 30px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--border);
  position: sticky; top: 0; z-index: 100;
}
.header h1 {
  font-size: 22px;
  background: linear-gradient(90deg, var(--accent), var(--gold));
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  display: flex; align-items: center; gap: 10px;
}
.header-controls { display: flex; gap: 10px; align-items: center; }

.btn {
  padding: 8px 18px;
  border: none;
  border-radius: 8px;
  cursor: pointer;
  font-size: 13px;
  font-weight: 600;
  transition: all .2s;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.btn-primary { background: var(--accent); color: #fff; }
.btn-primary:hover { background: #d63050; transform: translateY(-1px); }
.btn-success { background: var(--green); color: #fff; }
.btn-success:hover { background: #00a344; }
.btn-danger { background: var(--red); color: #fff; }
.btn-danger:hover { background: #d50032; }
.btn-outline {
  background: transparent;
  color: var(--text);
  border: 1px solid var(--border);
}
.btn-outline:hover { border-color: var(--accent); color: var(--accent); }
.btn-sm { padding: 5px 12px; font-size: 12px; }

.tabs {
  display: flex;
  gap: 0;
  padding: 0 30px;
  background: var(--card);
  border-bottom: 1px solid var(--border);
}
.tab {
  padding: 14px 24px;
  cursor: pointer;
  font-size: 14px;
  color: var(--text2);
  border-bottom: 2px solid transparent;
  transition: all .2s;
}
.tab:hover { color: var(--text); }
.tab.active { color: var(--accent); border-bottom-color: var(--accent); }

.container { max-width: 1400px; margin: 0 auto; padding: 24px 30px; }
.panel { display: none; }
.panel.active { display: block; }

/* 搜索添加 */
.search-bar {
  display: flex; gap: 10px; margin-bottom: 20px;
}
.search-bar input {
  flex: 1;
  padding: 10px 16px;
  background: var(--card2);
  border: 1px solid var(--border);
  border-radius: 8px;
  color: var(--text);
  font-size: 14px;
  outline: none;
  transition: border-color .2s;
}
.search-bar input:focus { border-color: var(--accent); }

.search-results {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  margin-bottom: 20px;
  overflow: hidden;
  display: none;
}
.search-results.show { display: block; }
.search-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
  transition: background .15s;
}
.search-item:hover { background: var(--card2); }
.search-item:last-child { border-bottom: none; }

/* 监控列表 */
.stock-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(340px, 1fr));
  gap: 16px;
}
.stock-card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 20px;
  transition: all .2s;
  position: relative;
}
.stock-card:hover { border-color: var(--accent); transform: translateY(-2px);
  box-shadow: 0 8px 25px rgba(233,69,96,.15); }
.stock-card.disabled { opacity: .5; }
.stock-name {
  font-size: 18px; font-weight: 700; margin-bottom: 2px;
}
.stock-code { color: var(--text2); font-size: 13px; }
.stock-price {
  font-size: 32px; font-weight: 700; margin: 12px 0 4px;
  font-variant-numeric: tabular-nums;
}
.stock-price.up { color: var(--red); }
.stock-price.down { color: var(--green); }
.stock-change { font-size: 15px; font-weight: 600; margin-bottom: 12px; }
.stock-change.up { color: var(--red); }
.stock-change.down { color: var(--green); }
.stock-meta {
  display: grid; grid-template-columns: 1fr 1fr; gap: 6px 16px;
  font-size: 12px; color: var(--text2); margin-bottom: 12px;
}
.stock-meta span { display: flex; justify-content: space-between; }
.stock-meta .val { color: var(--text); }
.stock-meta .val.up { color: var(--red); }
.stock-meta .val.dn { color: var(--green); }
.stock-thresholds {
  display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 12px;
}
.tag {
  padding: 3px 8px; border-radius: 4px; font-size: 11px;
  background: rgba(233,69,96,.15); color: var(--accent);
}
.tag.green { background: rgba(0,200,83,.15); color: var(--green); }
.tag.gold { background: rgba(245,166,35,.15); color: var(--gold); }
.stock-actions {
  display: flex; gap: 8px; justify-content: flex-end;
}
.fund-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
}
.fund-card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  transition: all .2s;
  position: relative;
  overflow: hidden;
}
.fund-card:hover { border-color: var(--accent); transform: translateY(-1px);
  box-shadow: 0 6px 20px rgba(233,69,96,.1); }
.fund-card .fc-header {
  display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 8px;
}
.fund-card .fc-name { font-size: 14px; font-weight: 600; line-height: 1.3; }
.fund-card .fc-code { font-size: 11px; color: var(--text2); }
.fund-card .fc-badge {
  font-size: 9px; padding: 2px 6px; border-radius: 3px; white-space: nowrap; flex-shrink: 0;
}
.fund-card .fc-badge.est { background: rgba(233,69,96,.12); color: var(--accent); }
.fund-card .fc-badge.nav { background: rgba(15,52,96,.5); color: var(--text2); }
.fund-card .fc-badge.today_nav { background: rgba(0,200,83,.15); color: #00c853; }
.fund-card .fc-price-row {
  display: flex; align-items: baseline; gap: 10px; margin-bottom: 6px;
}
.fund-card .fc-nav { font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; }
.fund-card .fc-nav.up { color: var(--red); }
.fund-card .fc-nav.down { color: var(--green); }
.fund-card .fc-pct { font-size: 13px; font-weight: 600; }
.fund-card .fc-pct.up { color: var(--red); }
.fund-card .fc-pct.down { color: var(--green); }
.fund-card .fc-divider {
  height: 1px; background: var(--border); margin: 8px 0;
}
.fund-card .fc-rows { font-size: 11px; color: var(--text2); }
.fund-card .fc-row {
  display: flex; justify-content: space-between; padding: 2.5px 0;
}
.fund-card .fc-row .v { color: var(--text); font-weight: 500; }
.fund-card .fc-row .v.up { color: var(--red); }
.fund-card .fc-row .v.dn { color: var(--green); }
.fund-card .fc-profit-bar {
  margin: 8px 0 6px;
  padding: 8px 10px;
  border-radius: 6px;
  display: flex; justify-content: space-between; align-items: center;
  font-size: 11px;
}
.fund-card .fc-profit-bar.up { background: rgba(255,23,68,.08); }
.fund-card .fc-profit-bar.dn { background: rgba(0,200,83,.08); }
.fund-card .fc-profit-bar .lbl { color: var(--text2); }
.fund-card .fc-profit-bar .amt { font-size: 15px; font-weight: 700; }
.fund-card .fc-profit-bar .amt.up { color: var(--red); }
.fund-card .fc-profit-bar .amt.dn { color: var(--green); }
.fund-card .fc-actions {
  display: flex; gap: 6px; justify-content: flex-end; margin-top: 6px;
}
@media (max-width: 768px) {
  .fund-grid { grid-template-columns: 1fr; }
}

/* 设置面板 */
.settings-section {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 24px;
  margin-bottom: 20px;
}
.settings-section h3 {
  font-size: 16px; margin-bottom: 16px;
  padding-bottom: 10px; border-bottom: 1px solid var(--border);
  display: flex; align-items: center; gap: 8px;
}
.form-row {
  display: flex; gap: 12px; margin-bottom: 12px; align-items: center; flex-wrap: wrap;
}
.form-row label {
  width: 120px; font-size: 13px; color: var(--text2); flex-shrink: 0;
}
.form-row input, .form-row select {
  flex: 1; min-width: 200px;
  padding: 8px 12px;
  background: var(--card2);
  border: 1px solid var(--border);
  border-radius: 6px;
  color: var(--text);
  font-size: 13px;
  outline: none;
}
.form-row input:focus, .form-row select:focus { border-color: var(--accent); }

.toggle {
  position: relative; width: 44px; height: 24px; cursor: pointer;
}
.toggle input { opacity: 0; width: 0; height: 0; }
.toggle .slider {
  position: absolute; top: 0; left: 0; right: 0; bottom: 0;
  background: var(--border); border-radius: 24px; transition: .3s;
}
.toggle .slider::before {
  content: ""; position: absolute;
  width: 18px; height: 18px; left: 3px; bottom: 3px;
  background: #fff; border-radius: 50%; transition: .3s;
}
.toggle input:checked + .slider { background: var(--accent); }
.toggle input:checked + .slider::before { transform: translateX(20px); }

/* 报警历史 */
.alert-list { display: flex; flex-direction: column; gap: 10px; }
.alert-item {
  background: var(--card);
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent);
  border-radius: 0 var(--radius) var(--radius) 0;
  padding: 14px 18px;
}
.alert-time { font-size: 12px; color: var(--text2); margin-bottom: 4px; }
.alert-title { font-size: 15px; font-weight: 600; margin-bottom: 6px; }
.alert-detail { font-size: 13px; color: var(--text2); }
.alert-detail li { margin-left: 16px; margin-top: 2px; }

.empty-state {
  text-align: center; padding: 60px 20px; color: var(--text2);
}
.empty-state .icon { font-size: 48px; margin-bottom: 16px; }

/* modal */
.modal-overlay {
  position: fixed; inset: 0; background: rgba(0,0,0,.6);
  z-index: 200; display: none; align-items: center; justify-content: center;
}
.modal-overlay.show { display: flex; }
.modal {
  background: var(--card); border: 1px solid var(--border);
  border-radius: var(--radius); padding: 28px; min-width: 420px; max-width: 90vw;
}
.modal h3 { margin-bottom: 20px; font-size: 18px; }
.modal .form-row label { width: 100px; }

.status-dot {
  width: 10px; height: 10px; border-radius: 50%;
  display: inline-block; margin-right: 6px;
}
.status-dot.on { background: var(--green); box-shadow: 0 0 6px var(--green); }
.status-dot.off { background: var(--red); }

@media (max-width: 768px) {
  .header { padding: 14px 16px; flex-wrap: wrap; gap: 10px; }
  .container { padding: 16px; }
  .stock-grid { grid-template-columns: 1fr; }
  .tabs { padding: 0 16px; overflow-x: auto; }
  .modal { min-width: auto; margin: 16px; }
}
</style>
</head>
<body>

<div class="header">
  <h1>📊 个人股票基金持仓监控</h1>
  <div class="header-controls">
    <span id="statusIndicator">
      <span class="status-dot off" id="statusDot"></span>
      <span id="statusText" style="font-size:13px;color:var(--text2)">已停止</span>
    </span>
    <button class="btn btn-success" id="btnStart" onclick="startMonitor()">▶ 启动监控</button>
    <button class="btn btn-danger" id="btnStop" onclick="stopMonitor()" style="display:none">⏹ 停止监控</button>
  </div>
</div>

<div class="tabs">
  <div class="tab active" data-tab="dashboard" onclick="switchTab('dashboard')">📈 股票行情</div>
  <div class="tab" data-tab="funds" onclick="switchTab('funds')">💰 基金估值</div>
  <div class="tab" data-tab="alerts" onclick="switchTab('alerts')">🔔 报警记录</div>
  <div class="tab" data-tab="settings" onclick="switchTab('settings')">⚙️ 系统设置</div>
</div>

<div class="container">
  <!-- 股票行情面板 -->
  <div class="panel active" id="panel-dashboard">
    <div class="search-bar">
      <input type="text" id="searchInput" placeholder="搜索股票代码或名称，如 600519 或 茅台 ..." oninput="onSearch(this.value)">
      <button class="btn btn-primary" onclick="onSearch(document.getElementById('searchInput').value)">🔍 搜索</button>
    </div>
    <div class="search-results" id="searchResults"></div>
    <div id="watchlistArea">
      <div class="empty-state" id="emptyState">
        <div class="icon">📭</div>
        <div>监控列表为空，请搜索并添加股票</div>
      </div>
      <div class="stock-grid" id="stockGrid"></div>
    </div>
  </div>

  <!-- 基金估值面板 -->
  <div class="panel" id="panel-funds">
    <div class="search-bar">
      <input type="text" id="fundSearchInput" placeholder="搜索基金代码或名称，如 110011 或 蓝筹 ..." oninput="onFundSearch(this.value)">
      <button class="btn btn-primary" onclick="onFundSearch(document.getElementById('fundSearchInput').value)">🔍 搜索</button>
    </div>
    <div class="search-results" id="fundSearchResults"></div>

    <!-- 持仓汇总 -->
    <div id="fundSummary" style="display:none;margin-bottom:16px;background:linear-gradient(135deg,var(--card) 0%,var(--accent2) 100%);border:1px solid var(--border);border-radius:10px;padding:16px 20px;">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px 24px;">
        <div>
          <div style="font-size:11px;color:var(--text2);letter-spacing:.5px;">持仓总市值</div>
          <div style="font-size:20px;font-weight:700;margin-top:2px;" id="fsTotalValue">--</div>
        </div>
        <div>
          <div style="font-size:11px;color:var(--text2);letter-spacing:.5px;">今日预估</div>
          <div style="font-size:20px;font-weight:700;margin-top:2px;" id="fsTodayProfit">--</div>
        </div>
        <div>
          <div style="font-size:11px;color:var(--text2);letter-spacing:.5px;">累计盈亏</div>
          <div style="font-size:20px;font-weight:700;margin-top:2px;" id="fsTotalProfit">--</div>
        </div>
        <div>
          <div style="font-size:11px;color:var(--text2);letter-spacing:.5px;">收益率</div>
          <div style="font-size:20px;font-weight:700;margin-top:2px;" id="fsTotalRate">--</div>
        </div>
        <button class="btn btn-outline btn-sm" onclick="pushFundDaily()" title="手动推送基金日报" style="margin-left:auto;">📤 推送日报</button>
      </div>
    </div>

    <div id="fundListArea">
      <div class="empty-state" id="fundEmpty">
        <div class="icon">📭</div>
        <div>基金列表为空，请搜索并添加基金</div>
      </div>
      <div class="fund-grid" id="fundGrid"></div>
    </div>
  </div>

  <!-- 编辑基金持仓弹窗 -->
  <div class="modal-overlay" id="fundEditModal">
    <div class="modal">
      <h3>💰 编辑基金持仓</h3>
      <input type="hidden" id="fundEditCode">
      <div class="form-row">
        <label>持有份额</label>
        <input type="number" id="fundEditShares" step="0.01" value="0" placeholder="如 1000.00">
      </div>
      <div class="form-row">
        <label>成本净值(元)</label>
        <input type="number" id="fundEditCost" step="0.0001" value="0" placeholder="如 1.5230">
      </div>
      <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:20px;">
        <button class="btn btn-outline" onclick="closeFundEditModal()">取消</button>
        <button class="btn btn-primary" onclick="saveFundHolding()">保存</button>
      </div>
    </div>
  </div>

  <!-- 添加基金弹窗 -->
  <div class="modal-overlay" id="fundAddModal">
    <div class="modal">
      <h3>➕ 添加基金</h3>
      <input type="hidden" id="fundAddCode">
      <input type="hidden" id="fundAddName">
      <div class="form-row">
        <label>基金</label>
        <input type="text" id="fundAddLabel" disabled>
      </div>
      <div class="form-row">
        <label>持有份额</label>
        <input type="number" id="fundAddShares" step="0.01" value="0" placeholder="如 1000.00（可稍后填写）">
      </div>
      <div class="form-row">
        <label>成本净值(元)</label>
        <input type="number" id="fundAddCost" step="0.0001" value="0" placeholder="如 1.5230（可稍后填写）">
      </div>
      <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:20px;">
        <button class="btn btn-outline" onclick="closeFundAddModal()">取消</button>
        <button class="btn btn-primary" onclick="confirmAddFund()">添加</button>
      </div>
    </div>
  </div>

  <!-- 报警记录面板 -->
  <div class="panel" id="panel-alerts">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px;">
      <h2 style="font-size:18px;">🔔 报警历史记录</h2>
      <button class="btn btn-outline btn-sm" onclick="clearAlerts()">🗑 清空记录</button>
    </div>
    <div class="alert-list" id="alertList">
      <div class="empty-state"><div class="icon">🔕</div><div>暂无报警记录</div></div>
    </div>
  </div>

  <!-- 设置面板 -->
  <div class="panel" id="panel-settings">
    <div class="settings-section">
      <h3>⏱ 监控设置</h3>
      <div class="form-row">
        <label>刷新间隔(秒)</label>
        <input type="number" id="cfgInterval" min="5" max="300" value="15">
      </div>
      <div class="form-row">
        <label>仅交易时段</label>
        <label class="toggle">
          <input type="checkbox" id="cfgTradingOnly" checked>
          <span class="slider"></span>
        </label>
      </div>
      <div class="form-row" style="margin-top:8px;">
        <label></label>
        <button class="btn btn-primary btn-sm" onclick="saveMonitorConfig()">保存监控设置</button>
      </div>
    </div>

    <div class="settings-section">
      <h3>💻 桌面通知</h3>
      <div class="form-row">
        <label>启用</label>
        <label class="toggle">
          <input type="checkbox" id="cfgDesktop" checked>
          <span class="slider"></span>
        </label>
      </div>
      <div class="form-row">
        <label>冷却时间(分)</label>
        <input type="number" id="cfgCooldown" min="1" max="60" value="5">
      </div>
    </div>

    <div class="settings-section">
      <h3>📧 邮件通知</h3>
      <div class="form-row">
        <label>启用</label>
        <label class="toggle">
          <input type="checkbox" id="cfgEmailEnabled">
          <span class="slider"></span>
        </label>
      </div>
      <div class="form-row">
        <label>SMTP 服务器</label>
        <input type="text" id="cfgSmtpHost" placeholder="smtp.qq.com">
      </div>
      <div class="form-row">
        <label>端口</label>
        <input type="number" id="cfgSmtpPort" value="465">
      </div>
      <div class="form-row">
        <label>发件邮箱</label>
        <input type="text" id="cfgEmailUser" placeholder="your@qq.com">
      </div>
      <div class="form-row">
        <label>授权码/密码</label>
        <input type="password" id="cfgEmailPass">
      </div>
      <div class="form-row">
        <label>收件邮箱</label>
        <input type="text" id="cfgEmailReceiver" placeholder="留空则同发件邮箱">
      </div>
      <div class="form-row">
        <label>SSL</label>
        <label class="toggle">
          <input type="checkbox" id="cfgEmailSSL" checked>
          <span class="slider"></span>
        </label>
      </div>
    </div>

    <div class="settings-section">
      <h3>📱 PushPlus 微信推送</h3>
      <div class="form-row">
        <label>启用</label>
        <label class="toggle">
          <input type="checkbox" id="cfgPPEnabled">
          <span class="slider"></span>
        </label>
      </div>
      <div class="form-row">
        <label>Token</label>
        <input type="text" id="cfgPPToken" placeholder="在 pushplus.plus 获取">
      </div>
    </div>

    <div class="settings-section">
      <h3>📡 Server酱推送</h3>
      <div class="form-row">
        <label>启用</label>
        <label class="toggle">
          <input type="checkbox" id="cfgSCEnabled">
          <span class="slider"></span>
        </label>
      </div>
      <div class="form-row">
        <label>SendKey</label>
        <input type="text" id="cfgSCKey" placeholder="在 sct.ftqq.com 获取">
      </div>
    </div>

    <div style="display:flex;gap:10px;margin-top:8px;">
      <button class="btn btn-primary" onclick="saveNotificationConfig()">💾 保存通知设置</button>
      <button class="btn btn-outline" onclick="testNotification()">🔔 发送测试通知</button>
    </div>
  </div>
</div>

<!-- 编辑阈值弹窗 -->
<div class="modal-overlay" id="editModal">
  <div class="modal">
    <h3>⚙️ 编辑报警阈值</h3>
    <input type="hidden" id="editSymbol">
    <div class="form-row">
      <label>涨幅报警(%)</label>
      <input type="number" id="editRise" step="0.1" value="5">
    </div>
    <div class="form-row">
      <label>跌幅报警(%)</label>
      <input type="number" id="editFall" step="0.1" value="-5">
    </div>
    <div class="form-row">
      <label>价格上限(元)</label>
      <input type="number" id="editUpper" step="0.01" value="0" placeholder="0 = 不启用">
    </div>
    <div class="form-row">
      <label>价格下限(元)</label>
      <input type="number" id="editLower" step="0.01" value="0" placeholder="0 = 不启用">
    </div>
    <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:20px;">
      <button class="btn btn-outline" onclick="closeEditModal()">取消</button>
      <button class="btn btn-primary" onclick="saveThresholds()">保存</button>
    </div>
  </div>
</div>

<script>
const API = '';
let refreshTimer = null;

function fv(v) { return v ? v.toFixed(2) : '--'; }
function fvol(v) {
  if (!v) return '--';
  if (v >= 1e8) return (v/1e8).toFixed(2) + '亿';
  if (v >= 1e4) return (v/1e4).toFixed(0) + '万';
  return v.toFixed(0);
}
function famt(v) {
  if (!v) return '--';
  if (v >= 1e8) return (v/1e8).toFixed(2) + '亿';
  if (v >= 1e4) return (v/1e4).toFixed(0) + '万';
  return v.toFixed(0);
}

// ─── Tab 切换 ───
function switchTab(name) {
  document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === name));
  document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === 'panel-' + name));
  if (name === 'alerts') loadAlerts();
  if (name === 'settings') loadSettings();
  if (name === 'funds') loadFundList();
}

// ─── 搜索股票 ───
let searchTimeout = null;
function onSearch(val) {
  clearTimeout(searchTimeout);
  if (!val.trim()) { document.getElementById('searchResults').classList.remove('show'); return; }
  searchTimeout = setTimeout(() => {
    fetch(API + '/api/search?q=' + encodeURIComponent(val))
      .then(r => r.json())
      .then(renderSearchResults);
  }, 300);
}

function renderSearchResults(data) {
  const el = document.getElementById('searchResults');
  if (!data.length) { el.classList.remove('show'); return; }
  el.innerHTML = data.map(s => `
    <div class="search-item">
      <div>
        <strong>${s.name}</strong>
        <span style="color:var(--text2);margin-left:8px;">${s.code} · ${s.market.toUpperCase()}</span>
        <span style="margin-left:12px;color:${s.change_pct >= 0 ? 'var(--red)' : 'var(--green)'}">${s.price.toFixed(2)} (${s.change_pct >= 0 ? '+' : ''}${s.change_pct.toFixed(2)}%)</span>
      </div>
      <button class="btn btn-primary btn-sm" onclick="addStock('${s.symbol}','${s.name}')">+ 添加</button>
    </div>
  `).join('');
  el.classList.add('show');
}

// ─── 添加/删除股票 ───
function addStock(symbol, name) {
  fetch(API + '/api/watchlist', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({symbol, name})
  }).then(() => {
    document.getElementById('searchResults').classList.remove('show');
    document.getElementById('searchInput').value = '';
    loadWatchlist();
  });
}

function removeStock(symbol) {
  if (!confirm('确认移除该股票？')) return;
  fetch(API + '/api/watchlist/' + symbol, {method: 'DELETE'}).then(() => loadWatchlist());
}

function toggleStock(symbol, enabled) {
  fetch(API + '/api/watchlist/' + symbol, {
    method: 'PUT',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({enabled})
  });
}

// ─── 加载监控列表 + 行情 ───
function loadWatchlist() {
  Promise.all([
    fetch(API + '/api/watchlist').then(r => r.json()),
    fetch(API + '/api/quotes').then(r => r.json())
  ]).then(([wl, quotes]) => renderWatchlist(wl, quotes));
}

function renderWatchlist(wl, quotes) {
  const grid = document.getElementById('stockGrid');
  const empty = document.getElementById('emptyState');
  if (!wl.length) {
    grid.innerHTML = '';
    empty.style.display = 'block';
    return;
  }
  empty.style.display = 'none';
  grid.innerHTML = wl.map(s => {
    const q = quotes[s.symbol] || {};
    const price = q.price || 0;
    const pct = q.change_pct || 0;
    const dir = pct >= 0 ? 'up' : 'down';
    const enabled = s.enabled !== false;
    return `
    <div class="stock-card ${enabled ? '' : 'disabled'}">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;">
        <div>
          <div class="stock-name">${s.name}</div>
          <div class="stock-code">${s.symbol.toUpperCase()}</div>
        </div>
        <label class="toggle" style="flex-shrink:0;">
          <input type="checkbox" ${enabled ? 'checked' : ''} onchange="toggleStock('${s.symbol}', this.checked)">
          <span class="slider"></span>
        </label>
      </div>
      <div class="stock-price ${dir}">${price ? price.toFixed(2) : '--'}</div>
      <div class="stock-change ${dir}">${price ? (pct >= 0 ? '+' : '') + pct.toFixed(2) + '%  ' + (q.change_amount >= 0 ? '+' : '') + (q.change_amount||0).toFixed(2) : '--'}</div>
      <div class="stock-meta">
        <span>今开 <b class="val ${q.open > q.prev_close ? 'up' : q.open < q.prev_close ? 'dn' : ''}">${fv(q.open)}</b></span>
        <span>昨收 <b class="val">${fv(q.prev_close)}</b></span>
        <span>最高 <b class="val up">${fv(q.high)}</b></span>
        <span>最低 <b class="val dn">${fv(q.low)}</b></span>
        <span>成交量 <b class="val">${fvol(q.volume)}</b></span>
        <span>成交额 <b class="val">${famt(q.amount)}</b></span>
        <span>换手率 <b class="val">${q.turnover_rate ? q.turnover_rate.toFixed(2)+'%' : '--'}</b></span>
        <span>市盈率 <b class="val">${q.pe_ratio ? q.pe_ratio.toFixed(1) : '--'}</b></span>
      </div>
      <div class="stock-thresholds">
        <span class="tag">涨 ≥${s.rise_threshold}%</span>
        <span class="tag green">跌 ≤${s.fall_threshold}%</span>
        ${s.price_upper ? `<span class="tag gold">上限 ¥${s.price_upper}</span>` : ''}
        ${s.price_lower ? `<span class="tag gold">下限 ¥${s.price_lower}</span>` : ''}
      </div>
      <div class="stock-actions">
        <button class="btn btn-outline btn-sm" onclick="openEditModal('${s.symbol}',${s.rise_threshold},${s.fall_threshold},${s.price_upper||0},${s.price_lower||0})">✏️ 阈值</button>
        <button class="btn btn-danger btn-sm" onclick="removeStock('${s.symbol}')">🗑</button>
      </div>
    </div>`;
  }).join('');
}

// ─── 编辑阈值弹窗 ───
function openEditModal(sym, rise, fall, upper, lower) {
  document.getElementById('editSymbol').value = sym;
  document.getElementById('editRise').value = rise;
  document.getElementById('editFall').value = fall;
  document.getElementById('editUpper').value = upper;
  document.getElementById('editLower').value = lower;
  document.getElementById('editModal').classList.add('show');
}
function closeEditModal() { document.getElementById('editModal').classList.remove('show'); }
function saveThresholds() {
  const sym = document.getElementById('editSymbol').value;
  fetch(API + '/api/watchlist/' + sym, {
    method: 'PUT',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      rise_threshold: parseFloat(document.getElementById('editRise').value),
      fall_threshold: parseFloat(document.getElementById('editFall').value),
      price_upper: parseFloat(document.getElementById('editUpper').value),
      price_lower: parseFloat(document.getElementById('editLower').value),
    })
  }).then(() => { closeEditModal(); loadWatchlist(); });
}

// ─── 报警历史 ───
function loadAlerts() {
  fetch(API + '/api/alerts').then(r => r.json()).then(data => {
    const el = document.getElementById('alertList');
    if (!data.length) {
      el.innerHTML = '<div class="empty-state"><div class="icon">🔕</div><div>暂无报警记录</div></div>';
      return;
    }
    el.innerHTML = data.map(a => `
      <div class="alert-item">
        <div class="alert-time">${a.time}</div>
        <div class="alert-title">${a.name}(${a.symbol}) · ${a.price.toFixed(2)} · <span style="color:${a.change_pct>=0?'var(--red)':'var(--green)'}">${a.change_pct>=0?'+':''}${a.change_pct.toFixed(2)}%</span></div>
        <ul class="alert-detail">${a.alerts.map(t => '<li>'+t+'</li>').join('')}</ul>
      </div>
    `).join('');
  });
}

function clearAlerts() {
  fetch(API + '/api/alerts', {method:'DELETE'}).then(() => loadAlerts());
}

// ─── 监控控制 ───
function updateMonitorUI(running) {
  document.getElementById('statusDot').className = 'status-dot ' + (running ? 'on' : 'off');
  document.getElementById('statusText').textContent = running ? '监控中' : '已停止';
  document.getElementById('btnStart').style.display = running ? 'none' : '';
  document.getElementById('btnStop').style.display = running ? '' : 'none';
}

function startMonitor() {
  fetch(API + '/api/monitor/start', {method:'POST'}).then(r => r.json()).then(d => {
    updateMonitorUI(d.running);
    startAutoRefresh();
  });
}

function stopMonitor() {
  fetch(API + '/api/monitor/stop', {method:'POST'}).then(r => r.json()).then(d => {
    updateMonitorUI(d.running);
    stopAutoRefresh();
  });
}

function loadMonitorStatus() {
  fetch(API + '/api/monitor/status').then(r => r.json()).then(d => {
    updateMonitorUI(d.running);
    if (d.running) startAutoRefresh();
  });
}

function startAutoRefresh() {
  stopAutoRefresh();
  loadWatchlist();
  refreshTimer = setInterval(() => {
    loadWatchlist();
    const activeTab = document.querySelector('.tab.active');
    if (activeTab && activeTab.dataset.tab === 'funds') loadFundList();
  }, 15000);
}

function stopAutoRefresh() {
  if (refreshTimer) { clearInterval(refreshTimer); refreshTimer = null; }
}

// ─── 设置 ───
function loadSettings() {
  fetch(API + '/api/monitor/status').then(r => r.json()).then(d => {
    document.getElementById('cfgInterval').value = d.interval;
    document.getElementById('cfgTradingOnly').checked = d.trading_hours_only;
  });
  fetch(API + '/api/notification').then(r => r.json()).then(d => {
    document.getElementById('cfgDesktop').checked = d.desktop_enabled !== false;
    document.getElementById('cfgCooldown').value = d.cooldown_minutes || 5;
    const e = d.email || {};
    document.getElementById('cfgEmailEnabled').checked = !!e.enabled;
    document.getElementById('cfgSmtpHost').value = e.smtp_host || '';
    document.getElementById('cfgSmtpPort').value = e.smtp_port || 465;
    document.getElementById('cfgEmailUser').value = e.username || '';
    document.getElementById('cfgEmailPass').value = e.password || '';
    document.getElementById('cfgEmailReceiver').value = e.receiver || '';
    document.getElementById('cfgEmailSSL').checked = e.use_ssl !== false;
    const pp = d.pushplus || {};
    document.getElementById('cfgPPEnabled').checked = !!pp.enabled;
    document.getElementById('cfgPPToken').value = pp.token || '';
    const sc = d.serverchan || {};
    document.getElementById('cfgSCEnabled').checked = !!sc.enabled;
    document.getElementById('cfgSCKey').value = sc.send_key || '';
  });
}

function saveMonitorConfig() {
  fetch(API + '/api/monitor/config', {
    method: 'PUT',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      interval_seconds: parseInt(document.getElementById('cfgInterval').value),
      trading_hours_only: document.getElementById('cfgTradingOnly').checked,
    })
  }).then(() => alert('监控设置已保存'));
}

function saveNotificationConfig() {
  fetch(API + '/api/notification', {
    method: 'PUT',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      desktop_enabled: document.getElementById('cfgDesktop').checked,
      cooldown_minutes: parseInt(document.getElementById('cfgCooldown').value),
      email: {
        enabled: document.getElementById('cfgEmailEnabled').checked,
        smtp_host: document.getElementById('cfgSmtpHost').value,
        smtp_port: parseInt(document.getElementById('cfgSmtpPort').value),
        username: document.getElementById('cfgEmailUser').value,
        password: document.getElementById('cfgEmailPass').value,
        receiver: document.getElementById('cfgEmailReceiver').value,
        use_ssl: document.getElementById('cfgEmailSSL').checked,
      },
      pushplus: {
        enabled: document.getElementById('cfgPPEnabled').checked,
        token: document.getElementById('cfgPPToken').value,
      },
      serverchan: {
        enabled: document.getElementById('cfgSCEnabled').checked,
        send_key: document.getElementById('cfgSCKey').value,
      },
    })
  }).then(() => alert('通知设置已保存'));
}

function testNotification() {
  fetch(API + '/api/notification/test', {method:'POST'}).then(r => r.json()).then(d => {
    const msgs = Object.entries(d.results).map(([k,v]) => `${k}: ${v ? '✅ 成功' : '❌ 失败'}`);
    alert('推送测试结果:\n' + msgs.join('\n'));
  });
}

// ─── 基金功能 ───
let fundRefreshTimer = null;

function onFundSearch(val) {
  clearTimeout(searchTimeout);
  if (!val.trim()) { document.getElementById('fundSearchResults').classList.remove('show'); return; }
  searchTimeout = setTimeout(() => {
    fetch(API + '/api/fund/search?q=' + encodeURIComponent(val))
      .then(r => r.json())
      .then(renderFundSearchResults);
  }, 300);
}

function renderFundSearchResults(data) {
  const el = document.getElementById('fundSearchResults');
  if (!data.length) { el.classList.remove('show'); return; }
  el.innerHTML = data.map(s => `
    <div class="search-item">
      <div>
        <strong>${s.name}</strong>
        <span style="color:var(--text2);margin-left:8px;">${s.code}</span>
        <span style="color:var(--text2);margin-left:8px;font-size:12px;">${s.type}</span>
      </div>
      <button class="btn btn-primary btn-sm" onclick="openFundAddModal('${s.code}','${s.name}')">+ 添加</button>
    </div>
  `).join('');
  el.classList.add('show');
}

function openFundAddModal(code, name) {
  document.getElementById('fundAddCode').value = code;
  document.getElementById('fundAddName').value = name;
  document.getElementById('fundAddLabel').value = name + ' (' + code + ')';
  document.getElementById('fundAddShares').value = 0;
  document.getElementById('fundAddCost').value = 0;
  document.getElementById('fundAddModal').classList.add('show');
  document.getElementById('fundSearchResults').classList.remove('show');
}
function closeFundAddModal() { document.getElementById('fundAddModal').classList.remove('show'); }
function confirmAddFund() {
  const code = document.getElementById('fundAddCode').value;
  const name = document.getElementById('fundAddName').value;
  const shares = parseFloat(document.getElementById('fundAddShares').value) || 0;
  const cost_nav = parseFloat(document.getElementById('fundAddCost').value) || 0;
  fetch(API + '/api/fundlist', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({code, name, shares, cost_nav})
  }).then(() => { closeFundAddModal(); document.getElementById('fundSearchInput').value=''; loadFundList(); });
}

function removeFund(code) {
  if (!confirm('确认移除该基金？')) return;
  fetch(API + '/api/fundlist/' + code, {method:'DELETE'}).then(() => loadFundList());
}

function openFundEditModal(code, shares, costNav) {
  document.getElementById('fundEditCode').value = code;
  document.getElementById('fundEditShares').value = shares;
  document.getElementById('fundEditCost').value = costNav;
  document.getElementById('fundEditModal').classList.add('show');
}
function closeFundEditModal() { document.getElementById('fundEditModal').classList.remove('show'); }
function saveFundHolding() {
  const code = document.getElementById('fundEditCode').value;
  fetch(API + '/api/fundlist/' + code, {
    method: 'PUT',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      shares: parseFloat(document.getElementById('fundEditShares').value),
      cost_nav: parseFloat(document.getElementById('fundEditCost').value),
    })
  }).then(() => { closeFundEditModal(); loadFundList(); });
}

function loadFundList() {
  fetch(API + '/api/fund/portfolio').then(r => r.json()).then(renderFundPortfolio);
}

function renderFundPortfolio(data) {
  const grid = document.getElementById('fundGrid');
  const empty = document.getElementById('fundEmpty');
  const summary = document.getElementById('fundSummary');

  if (!data.items || !data.items.length) {
    grid.innerHTML = '';
    empty.style.display = 'block';
    summary.style.display = 'none';
    return;
  }
  empty.style.display = 'none';
  summary.style.display = 'block';

  const tp = data.total_today_profit;
  const tpAll = data.total_profit;
  document.getElementById('fsTotalValue').innerHTML = `<span>${data.total_value.toFixed(2)}</span><span style="font-size:12px;color:var(--text2);margin-left:4px;">元</span>`;
  document.getElementById('fsTodayProfit').innerHTML = `<span style="color:${tp>=0?'var(--red)':'var(--green)'}">${tp>=0?'+':''}${tp.toFixed(2)}</span><span style="font-size:12px;color:var(--text2);margin-left:4px;">元</span>`;
  document.getElementById('fsTotalProfit').innerHTML = `<span style="color:${tpAll>=0?'var(--red)':'var(--green)'}">${tpAll>=0?'+':''}${tpAll.toFixed(2)}</span><span style="font-size:12px;color:var(--text2);margin-left:4px;">元</span>`;
  document.getElementById('fsTotalRate').innerHTML = `<span style="color:${data.total_profit_rate>=0?'var(--red)':'var(--green)'}">${data.total_profit_rate>=0?'+':''}${data.total_profit_rate.toFixed(2)}%</span>`;

  grid.innerHTML = data.items.map(f => {
    const dir = f.gszzl >= 0 ? 'up' : 'down';
    const hasHold = f.shares > 0;
    const src = f.source;
    const badgeMap = {estimation:'盘中估值', today_nav:'当日净值', nav:'最新净值'};
    const badgeCls = src === 'estimation' ? 'est' : src === 'today_nav' ? 'today_nav' : 'nav';
    const navLabel = src === 'estimation' ? '昨日净值' : src === 'today_nav' ? '昨日净值' : '前日净值';
    const profitLabel = src === 'today_nav' ? '当日盈亏' : src === 'estimation' ? '今日预估' : '最新盈亏';
    const mainLabel = src === 'today_nav' ? '当日净值' : src === 'estimation' ? '估算净值' : '最新净值';
    const tpDir = f.today_profit >= 0 ? 'up' : 'dn';
    const allDir = f.total_profit >= 0 ? 'up' : 'dn';
    return `
    <div class="fund-card">
      <div class="fc-header">
        <div>
          <div class="fc-name">${f.name || f.code}</div>
          <div class="fc-code">${f.code}${f.gztime ? ' · '+f.gztime : ''}</div>
        </div>
        <span class="fc-badge ${badgeCls}">${badgeMap[src]||'--'}</span>
      </div>
      <div class="fc-price-row">
        <span class="fc-nav ${dir}">${f.gsz ? f.gsz.toFixed(4) : '--'}</span>
        <span class="fc-pct ${dir}">${f.gsz ? (f.gszzl>=0?'+':'')+f.gszzl.toFixed(2)+'%' : ''}</span>
      </div>
      ${hasHold ? `
      <div class="fc-profit-bar ${tpDir}">
        <div><span class="lbl">${profitLabel}</span></div>
        <span class="amt ${tpDir}">${f.today_profit>=0?'+':''}${f.today_profit.toFixed(2)}</span>
      </div>
      <div class="fc-rows">
        <div class="fc-row"><span>${navLabel}</span><span class="v">${f.dwjz ? f.dwjz.toFixed(4) : '--'}</span></div>
        <div class="fc-row"><span>份额 / 成本</span><span class="v">${f.shares.toFixed(2)} / ${f.cost_nav?f.cost_nav.toFixed(4):'--'}</span></div>
        <div class="fc-row"><span>持仓市值</span><span class="v">${f.hold_value.toFixed(2)}</span></div>
        <div class="fc-row"><span>累计盈亏</span><span class="v ${allDir}">${f.total_profit>=0?'+':''}${f.total_profit.toFixed(2)} (${f.profit_rate>=0?'+':''}${f.profit_rate.toFixed(2)}%)</span></div>
      </div>
      ` : `
      <div class="fc-divider"></div>
      <div class="fc-rows">
        <div class="fc-row"><span>${navLabel}</span><span class="v">${f.dwjz ? f.dwjz.toFixed(4) : '--'}</span></div>
        <div style="font-size:11px;color:var(--text2);padding:6px 0 2px;">暂未设置持仓</div>
      </div>
      `}
      <div class="fc-actions">
        <button class="btn btn-outline btn-sm" onclick="openFundEditModal('${f.code}',${f.shares},${f.cost_nav})">✏️ 持仓</button>
        <button class="btn btn-danger btn-sm" onclick="removeFund('${f.code}')">🗑</button>
      </div>
    </div>`;
  }).join('');
}

function pushFundDaily() {
  fetch(API + '/api/fund/push_daily', {method:'POST'}).then(r => r.json()).then(d => {
    alert(d.ok ? '基金日报已推送' : ('推送失败: ' + (d.error||'')));
  });
}

// ─── 初始化 ───
loadWatchlist();
loadMonitorStatus();
</script>
</body>
</html>
"""


# ─── 启动 ────────────────────────────────────────────

def main():
    scheduler.start()
    interval = cfg_mgr.get_monitor_config().get("interval_seconds", 15)
    scheduler.add_job(monitor.tick, "interval", seconds=interval,
                      id="stock_monitor_tick", replace_existing=True)
    scheduler.add_job(monitor.fund_tick, "interval", seconds=max(interval, 30),
                      id="fund_monitor_tick", replace_existing=True)

    port = 13590
    logger.info("个人持仓监控系统启动: http://127.0.0.1:%d", port)
    Timer(1.5, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    app.run(host="127.0.0.1", port=port, debug=False)


if __name__ == "__main__":
    main()
