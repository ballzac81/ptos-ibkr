"""
signal_tracker.py
Tracks the armed buy/sell state per ticker with configurable window timeouts.
A signal arms the bot; a trend confirmation fires the trade.
Repeated signals refresh the window rather than cancelling it.
"""

import time
import logging
import os
from threading import Lock

logger = logging.getLogger(__name__)

WINDOW_SECONDS = int(os.environ.get('WINDOW_SECONDS', '144000'))  # 40h default (10x 4h candles)


class TickerState:
    def __init__(self):
        self.buy_armed = False
        self.buy_armed_at = None
        self.sell_armed = False
        self.sell_armed_at = None
        self.in_position = False        # Long position open
        self.in_short = False           # Short position open
        self.cooldown_until = None      # Don't re-enter until this timestamp


class SignalTracker:
    def __init__(self):
        self._states: dict[str, TickerState] = {}
        self._lock = Lock()
        self.window = WINDOW_SECONDS
        self.cooldown_seconds = int(os.environ.get('COOLDOWN_SECONDS', '0'))

    def _get(self, ticker: str) -> TickerState:
        if ticker not in self._states:
            self._states[ticker] = TickerState()
        return self._states[ticker]

    # ------------------------------------------------------------------
    # Signal arming
    # ------------------------------------------------------------------

    def arm_buy(self, ticker: str) -> dict:
        """Arm (or refresh) the buy signal for a ticker."""
        with self._lock:
            s = self._get(ticker)

            # Check cooldown
            if s.cooldown_until and time.time() < s.cooldown_until:
                remaining = int(s.cooldown_until - time.time())
                logger.info(f"{ticker}: buy signal ignored — cooldown active ({remaining}s remaining)")
                return {'status': 'cooldown', 'ticker': ticker, 'cooldown_remaining': remaining}

            s.buy_armed = True
            s.buy_armed_at = time.time()
            logger.info(f"{ticker}: BUY armed (window {self.window}s)")
            return {'status': 'armed', 'ticker': ticker}

    def arm_sell(self, ticker: str) -> dict:
        """Arm (or refresh) the sell signal for a ticker."""
        with self._lock:
            s = self._get(ticker)
            s.sell_armed = True
            s.sell_armed_at = time.time()
            logger.info(f"{ticker}: SELL armed (window {self.window}s)")
            return {'status': 'armed', 'ticker': ticker}

    # ------------------------------------------------------------------
    # Trend confirmation checks
    # ------------------------------------------------------------------

    def should_buy(self, ticker: str) -> bool:
        """Returns True if buy is armed, within window, not already long, not in cooldown."""
        with self._lock:
            s = self._get(ticker)
            if not s.buy_armed:
                return False
            if s.in_position:
                logger.info(f"{ticker}: trend-up received but already in position")
                return False
            if s.cooldown_until and time.time() < s.cooldown_until:
                logger.info(f"{ticker}: trend-up received but in cooldown")
                return False
            if time.time() - s.buy_armed_at > self.window:
                logger.info(f"{ticker}: buy signal expired")
                s.buy_armed = False
                return False
            return True

    def should_sell(self, ticker: str) -> bool:
        """Returns True if sell is armed within window and we have a position to act on."""
        with self._lock:
            s = self._get(ticker)
            if not s.sell_armed:
                return False
            if not s.in_position and not s.in_short:
                logger.info(f"{ticker}: trend-down received but no position open")
                return False
            if time.time() - s.sell_armed_at > self.window:
                logger.info(f"{ticker}: sell signal expired")
                s.sell_armed = False
                return False
            return True

    # ------------------------------------------------------------------
    # State updates (called by trader after orders fill)
    # ------------------------------------------------------------------

    def on_bought(self, ticker: str):
        with self._lock:
            s = self._get(ticker)
            s.buy_armed = False
            s.in_position = True
            logger.info(f"{ticker}: marked as in_position=True")

    def on_sold(self, ticker: str):
        with self._lock:
            s = self._get(ticker)
            s.sell_armed = False
            s.in_position = False
            s.in_short = False
            if self.cooldown_seconds > 0:
                s.cooldown_until = time.time() + self.cooldown_seconds
                logger.info(f"{ticker}: cooldown set for {self.cooldown_seconds}s")
            logger.info(f"{ticker}: position closed")

    def on_shorted(self, ticker: str):
        with self._lock:
            s = self._get(ticker)
            s.sell_armed = False
            s.in_short = True
            logger.info(f"{ticker}: marked as in_short=True")

    def on_stop_hit(self, ticker: str):
        """Called by position monitor when trailing stop fires."""
        self.on_sold(ticker)

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def status(self) -> dict:
        with self._lock:
            result = {}
            now = time.time()
            for ticker, s in self._states.items():
                buy_window_remaining = None
                sell_window_remaining = None
                if s.buy_armed and s.buy_armed_at:
                    buy_window_remaining = max(0, int(self.window - (now - s.buy_armed_at)))
                if s.sell_armed and s.sell_armed_at:
                    sell_window_remaining = max(0, int(self.window - (now - s.sell_armed_at)))

                result[ticker] = {
                    'buy_armed': s.buy_armed,
                    'buy_window_remaining_s': buy_window_remaining,
                    'sell_armed': s.sell_armed,
                    'sell_window_remaining_s': sell_window_remaining,
                    'in_position': s.in_position,
                    'in_short': s.in_short,
                    'cooldown_until': s.cooldown_until,
                    'cooldown_remaining_s': max(0, int(s.cooldown_until - now)) if s.cooldown_until else 0,
                }
            return result
