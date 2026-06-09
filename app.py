import os
import re
import logging
import threading
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

from flask import Flask, request, jsonify
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from signal_tracker import SignalTracker
from ibkr_trader import IBKRTrader
from position_monitor import PositionMonitor
from telegram_notify import TelegramNotify

SECRET_TOKEN = os.environ.get("SECRET_TOKEN", "")
if not SECRET_TOKEN:
    logger.warning("SECRET_TOKEN is not set -- all webhook requests will be accepted!")

notifier = TelegramNotify()
trader   = IBKRTrader()
tracker  = SignalTracker()
monitor  = PositionMonitor(trader, tracker, notifier)

_monitor_thread = threading.Thread(target=monitor.run, daemon=True, name="position-monitor")
_monitor_thread.start()

_TICKER_RE = re.compile(r"^[A-Z0-9]{1,10}$")


def _cf_aware_ip():
    return request.headers.get("CF-Connecting-IP") or get_remote_address()


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024

limiter = Limiter(
    app=app,
    key_func=_cf_aware_ip,
    default_limits=["30 per minute"],
    storage_uri="memory://",
)


def _verify(data):
    if not SECRET_TOKEN:
        return True
    return data.get("token") == SECRET_TOKEN


def _ticker(data):
    raw = str(data.get("ticker") or data.get("symbol") or data.get("coin") or "")
    ticker = raw.split("/")[0].split(":")[0].strip().upper()
    if not _TICKER_RE.match(ticker):
        return None
    return ticker


def _bad(msg, code=400):
    return jsonify({"error": msg}), code


@app.route("/buy-signal", methods=["POST"])
@limiter.limit("30 per minute")
def buy_signal():
    data = request.get_json(silent=True) or {}
    if not _verify(data):
        return _bad("unauthorized", 401)
    ticker = _ticker(data)
    if not ticker:
        return _bad("valid ticker is required")
    result = tracker.arm_buy(ticker)
    if result["status"] == "cooldown":
        notifier.send("BUY SIGNAL ignored (cooldown): %s" % ticker)
        return jsonify(result)
    notifier.send("BUY SIGNAL armed: %s" % ticker)
    logger.info("[webhook] buy-signal: %s", ticker)
    return jsonify(result)


@app.route("/trend-up", methods=["POST"])
@limiter.limit("30 per minute")
def trend_up():
    data = request.get_json(silent=True) or {}
    if not _verify(data):
        return _bad("unauthorized", 401)
    ticker = _ticker(data)
    if not ticker:
        return _bad("valid ticker is required")
    if not tracker.should_buy(ticker):
        msg = "TREND-UP for %s: buy not armed or already in position" % ticker
        logger.info("[webhook] %s", msg)
        return jsonify({"status": "ignored", "reason": msg})
    try:
        result = trader.execute_buy(ticker)
        tracker.on_bought(ticker)
        buy_action = next(
            (a for a in result.get("actions", [result]) if a.get("action") == "buy"),
            None,
        )
        if buy_action:
            monitor.on_entry(buy_action["ticker"], buy_action["price"])
        notifier.send("LONG OPENED: %s" % ticker)
        logger.info("[webhook] trend-up executed: %s", result)
        return jsonify({"status": "executed", "result": result})
    except Exception as exc:
        logger.error("[webhook] trend-up failed for %s: %s", ticker, exc)
        notifier.send("BUY FAILED: %s -- %s" % (ticker, exc))
        return _bad(str(exc), 500)


@app.route("/sell-signal", methods=["POST"])
@limiter.limit("30 per minute")
def sell_signal():
    data = request.get_json(silent=True) or {}
    if not _verify(data):
        return _bad("unauthorized", 401)
    ticker = _ticker(data)
    if not ticker:
        return _bad("valid ticker is required")
    result = tracker.arm_sell(ticker)
    notifier.send("SELL SIGNAL armed: %s" % ticker)
    logger.info("[webhook] sell-signal: %s", ticker)
    return jsonify(result)


@app.route("/trend-down", methods=["POST"])
@limiter.limit("30 per minute")
def trend_down():
    data = request.get_json(silent=True) or {}
    if not _verify(data):
        return _bad("unauthorized", 401)
    ticker = _ticker(data)
    if not ticker:
        return _bad("valid ticker is required")
    if not tracker.should_sell(ticker):
        msg = "TREND-DOWN for %s: sell not armed or no open position" % ticker
        logger.info("[webhook] %s", msg)
        return jsonify({"status": "ignored", "reason": msg})
    try:
        result = trader.execute_sell(ticker)
        tracker.on_sold(ticker)
        monitor.on_exit(ticker)
        notifier.send("POSITION CLOSED: %s (mode: %s)" % (ticker, result.get("sell_mode")))
        logger.info("[webhook] trend-down executed: %s", result)
        return jsonify({"status": "executed", "result": result})
    except Exception as exc:
        logger.error("[webhook] trend-down failed for %s: %s", ticker, exc)
        notifier.send("SELL FAILED: %s -- %s" % (ticker, exc))
        return _bad(str(exc), 500)


@app.route("/status", methods=["GET"])
def status():
    return jsonify({
        "ibkr_connected": trader.is_connected(),
        "market_hours":   trader.is_market_hours(),
        "signals":        tracker.status(),
        "config": {
            "sell_mode":             os.environ.get("SELL_MODE", "close_long"),
            "bull_ticker":           os.environ.get("BULL_TICKER", ""),
            "bear_ticker":           os.environ.get("BEAR_TICKER", ""),
            "position_size_pct":     float(os.environ.get("POSITION_SIZE_PCT", "0.10")),
            "max_position_size_pct": float(os.environ.get("MAX_POSITION_SIZE_PCT", "0.50")),
            "trailing_stop_pct":     float(os.environ.get("TRAILING_STOP_PCT", "0.05")),
            "cooldown_seconds":      int(os.environ.get("COOLDOWN_SECONDS", "0")),
            "window_seconds":        int(os.environ.get("WINDOW_SECONDS", "144000")),
            "exchange":              os.environ.get("EXCHANGE", "SMART"),
            "currency":              os.environ.get("CURRENCY", "USD"),
            "ib_port":               int(os.environ.get("IB_PORT", "4004")),
        },
    })


@app.route("/positions", methods=["GET"])
def positions():
    try:
        return jsonify({
            "positions":    trader.get_all_positions(),
            "equity":       trader.get_equity(),
            "buying_power": trader.get_buying_power(),
            "market_hours": trader.is_market_hours(),
        })
    except Exception as exc:
        return _bad(str(exc), 500)


@app.route("/health", methods=["GET"])
def health():
    return jsonify({
        "status":         "ok",
        "ibkr_connected": trader.is_connected(),
        "market_hours":   trader.is_market_hours(),
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5005"))
    app.run(host="0.0.0.0", port=port)
