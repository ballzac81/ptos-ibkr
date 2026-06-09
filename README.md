# PTOS — IBKR Edition

A TradingView webhook signal sequencer that executes stock trades on **Interactive Brokers** using a 2-step confirmation system. Trades only fire when a directional signal is confirmed by a trend change — filtering noise and reducing false entries.

Runs as a Docker stack on an always-on server (Unraid or any Linux host) so your PC doesn't need to be on.

> ⚠️ **Always start on paper trading before using real funds.** See [Step 5](#5-test-on-paper-trading-first).

---

## How It Works

The bot receives HTTP webhooks from TradingView alerts and uses a two-step confirmation before placing any order.

### Buy flow

```
/buy-signal   ← your buy indicator fires  (repeated fires refresh the window)
      ↓  bot armed, waiting...
/trend-up     ← trend confirms upward → LONG opened on IBKR
```

### Sell flow

```
/sell-signal  ← your sell indicator fires  (repeated fires refresh the window)
      ↓  bot armed, waiting...
/trend-down   ← trend confirms downward → position closed (or short opened)
```

The **trailing stop** runs as a background process at all times during market hours. Once in a position it tracks the highest price reached and closes automatically if price pulls back by `TRAILING_STOP_PCT`. After any close, a configurable cooldown prevents immediate re-entry.

### Sell modes

| `SELL_MODE`  | What happens on `/trend-down`                          |
|--------------|--------------------------------------------------------|
| `close_long` | Close the long and go flat — **cash account safe** (default) |
| `paired_etf` | Close `BULL_TICKER` (if held) and buy `BEAR_TICKER` — **cash account safe, always invested** |
| `short`      | Close the long then open a short — **margin required** |
| `open_short` | Open a short without touching the long — **margin required, advanced** |

### Paired ETF mode

`paired_etf` is designed for cash accounts that want to stay invested through both uptrends and downtrends by rotating between a long ETF and an inverse (bear) ETF.

| Signal | Action |
|---|---|
| trend-up | Close `BEAR_TICKER` (if held) → buy `BULL_TICKER` |
| trend-down | Close `BULL_TICKER` (if held) → buy `BEAR_TICKER` |

Configure your pair in `.env`:

```
SELL_MODE=paired_etf
BULL_TICKER=GGUS       # Your long ETF
BEAR_TICKER=BBUS       # Your inverse/bear ETF
EXCHANGE=ASX
CURRENCY=AUD
```

The TradingView alert can be on any instrument (the index, a correlated stock, etc.) — the bot always trades the configured pair regardless of the `ticker` in the webhook payload.

> **Note:** In `paired_etf` mode the `ticker` field in the webhook is ignored. You can set it to anything — your chart symbol, the index you're reading, or a fixed string like `"PAIR"`. The bot only ever trades `BULL_TICKER` and `BEAR_TICKER`.

### Architecture

```
TradingView alerts
      │  HTTPS (Cloudflare Tunnel)
      ▼
┌─────────────────────┐
│   ptos-ibkr         │  Flask webhook server + trailing stop monitor
│   (Docker)          │
└──────────┬──────────┘
           │  ib_insync (localhost)
┌──────────▼──────────┐
│   ib-gateway        │  IB Gateway — manages IBKR session & API
│   (Docker)          │
└─────────────────────┘
           │
      IBKR servers
```

The two containers communicate over an internal Docker network. Neither is exposed to the internet — inbound HTTPS traffic arrives via your existing Cloudflare Tunnel and is forwarded to port 5005 on the host, which is bound to `127.0.0.1` only.

---

## Prerequisites

- **Docker** and **Docker Compose** installed on your server
- An **Interactive Brokers** account (paper or live)
- A **domain name** managed by Cloudflare
- A **Cloudflare Tunnel** already running on your server (the `cloudflared` container)
- A **TradingView** account with at least one indicator that generates buy/sell signals

---

## Installation

### 1. Get the code

```bash
git clone https://github.com/YOUR_GITHUB_USERNAME/ptos-ibkr.git
cd ptos-ibkr
```

### 2. Create your `.env` file

```bash
cp .env.example .env
```

Open `.env` in a text editor and fill in the required values (see [Configuration Reference](#configuration-reference) below).

Generate a secure secret token:

```bash
openssl rand -hex 24
```

Paste the result as `SECRET_TOKEN` in your `.env`. Every TradingView alert will need to include this token — it prevents anyone else from triggering your bot.

### 3. Configure Cloudflare Tunnel

In the [Cloudflare Zero Trust dashboard](https://one.dash.cloudflare.com):

1. Go to **Networks → Tunnels** and click your existing tunnel
2. Click **Edit → Public Hostnames → Add a hostname**
3. Fill in:
   - **Subdomain:** `ptos` (or whatever you prefer)
   - **Domain:** `yourdomain.com`
   - **Service:** `http://localhost:5005`
4. Save

Your webhook base URL will be `https://ptos.yourdomain.com`.

### 4. Build and start the containers

```bash
docker compose up -d
```

This starts two containers:

- **ib-gateway** — downloads and runs IB Gateway, handles the IBKR session
- **ptos-ibkr** — the Flask webhook server and position monitor

### 5. Complete the IB Gateway first-time login

IB Gateway needs a one-time interactive login on first start. Connect a VNC viewer to your server on port `5900`:

- **Windows:** Use the built-in Remote Desktop Connection or download [RealVNC Viewer](https://www.realvnc.com/en/connect/download/viewer/)
- **Mac:** Open Finder → Go → Connect to Server → `vnc://your-server-ip:5900`

You will see the IB Gateway login screen. Enter your IBKR username and password, complete any two-factor authentication, and click **Login**. After a successful login you can close the VNC connection — the container handles re-login automatically every ~24 hours going forward.

### 6. Test on paper trading first

With `TRADING_MODE=paper` and `IB_PORT=4004` in your `.env`, verify the stack is working:

```bash
# Health check — should show ibkr_connected: true
curl https://ptos.yourdomain.com/health

# Check signal state and config
curl https://ptos.yourdomain.com/status

# Check positions (should be empty on a fresh paper account)
curl https://ptos.yourdomain.com/positions
```

Simulate the full signal flow manually:

```bash
SECRET="your_secret_token_here"

# 1. Arm the buy
curl -X POST https://ptos.yourdomain.com/buy-signal \
  -H "Content-Type: application/json" \
  -d "{\"ticker\": \"AAPL\", \"token\": \"$SECRET\"}"

# 2. Confirm the trend — this should place a paper buy order
curl -X POST https://ptos.yourdomain.com/trend-up \
  -H "Content-Type: application/json" \
  -d "{\"ticker\": \"AAPL\", \"token\": \"$SECRET\"}"

# 3. Check the position was opened
curl https://ptos.yourdomain.com/positions
```

### 7. Set up TradingView alerts

Create **4 alerts** on your TradingView chart — one per webhook endpoint.

**Alert message body** (same JSON for all four, just change the URL):

```json
{
  "ticker": "{{ticker}}",
  "token": "your_secret_token_here"
}
```

> `{{ticker}}` is a TradingView variable that automatically fills in the symbol of the chart the alert is on (e.g. `AAPL`, `TSLA`). You can also hard-code the symbol if you prefer.

| Alert trigger | Webhook URL |
|---|---|
| Buy indicator fires | `https://ptos.yourdomain.com/buy-signal` |
| Trend turns up | `https://ptos.yourdomain.com/trend-up` |
| Sell indicator fires | `https://ptos.yourdomain.com/sell-signal` |
| Trend turns down | `https://ptos.yourdomain.com/trend-down` |

Set the alert trigger condition to **"Once per bar close"** to avoid duplicate signals within the same candle.

**Multi-ticker:** create separate sets of 4 alerts per stock. Each alert fires with its own `{{ticker}}` so the bot tracks them independently.

### 8. Go live

Once you're satisfied with paper trading results:

1. Edit `.env`:
   ```
   TRADING_MODE=live
   IB_PORT=4002
   ```
2. Restart the stack:
   ```bash
   docker compose restart
   ```
3. VNC in to complete the live account login if prompted (port `5900`)

---

## Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/buy-signal` | POST | Arm buy watch for a ticker |
| `/trend-up` | POST | Trend confirmed up → open long |
| `/sell-signal` | POST | Arm sell watch for a ticker |
| `/trend-down` | POST | Trend confirmed down → close/short |
| `/status` | GET | Armed state, cooldowns, config |
| `/positions` | GET | Live IBKR positions and equity |
| `/health` | GET | IB Gateway connectivity check |

All `POST` endpoints expect a JSON body:

```json
{
  "ticker": "AAPL",
  "token": "your_secret_token"
}
```

---

## Configuration Reference

All settings live in `.env`. Copy `.env.example` to get started.

### IBKR login

| Variable | Description |
|---|---|
| `IBKR_USERNAME` | Your IBKR username |
| `IBKR_PASSWORD` | Your IBKR password |
| `TRADING_MODE` | `paper` or `live` |

### IB Gateway connection

| Variable | Default | Description |
|---|---|---|
| `IB_HOST` | `ib-gateway` | Docker service name — don't change |
| `IB_PORT` | `4004` | `4004` = paper, `4002` = live |
| `IB_CLIENT_ID` | `1` | Change if running multiple bots against the same gateway |

### Exchange and market hours

| Variable | Default | Description |
|---|---|---|
| `EXCHANGE` | `SMART` | IBKR exchange. `SMART` for US stocks (auto-routes), `ASX` for Australian stocks, `NASDAQ` / `NYSE` for direct routing |
| `CURRENCY` | `USD` | `USD` for US stocks, `AUD` for ASX stocks |
| `MARKET_TZ` | `America/New_York` | Timezone for market hours check. Use `Australia/Sydney` for ASX |
| `MARKET_OPEN` | `09:30` | Market open time in HH:MM (NYSE=09:30, ASX=10:00) |
| `MARKET_CLOSE` | `16:00` | Market close time in HH:MM |

**Common exchange configs:**

| Market | `EXCHANGE` | `CURRENCY` | `MARKET_TZ` | `MARKET_OPEN` |
|---|---|---|---|---|
| US (NYSE/NASDAQ) | `SMART` | `USD` | `America/New_York` | `09:30` |
| ASX | `ASX` | `AUD` | `Australia/Sydney` | `10:00` |

### Webhook security

| Variable | Description |
|---|---|
| `SECRET_TOKEN` | Random string included in every TradingView alert. Generate with `openssl rand -hex 24` |

### Position sizing

| Variable | Default | Description |
|---|---|---|
| `POSITION_SIZE_PCT` | `0.10` | Fraction of equity per trade (0.10 = 10%) |
| `MAX_POSITION_SIZE_PCT` | `0.50` | Hard cap on notional exposure (safety ceiling) |

### Sell behaviour

| Variable | Default | Description |
|---|---|---|
| `SELL_MODE` | `close_long` | `close_long` · `short` · `open_short` |
| `SELL_PCT` | `1.0` | Fraction of long to close (`close_long` mode only) |

### Trailing stop

| Variable | Default | Description |
|---|---|---|
| `TRAILING_STOP_PCT` | `0.05` | Close if price pulls back this % from peak. `0` = disabled |
| `MONITOR_INTERVAL_SECONDS` | `30` | How often the trailing stop checks positions |

### Cooldown & signal window

| Variable | Default | Description |
|---|---|---|
| `COOLDOWN_SECONDS` | `0` | Wait after any close before accepting new buys (`0` = off) |
| `WINDOW_SECONDS` | `144000` | Max time between a signal and its trend confirmation |

**Window sizing guide:**

| Timeframe | Candles | `WINDOW_SECONDS` |
|---|---|---|
| 1h | 10 | 36000 |
| 4h | 10 | 144000 |
| 1d | 5 | 432000 |

### Telegram (optional)

| Variable | Description |
|---|---|
| `TELEGRAM_TOKEN` | Bot token from [@BotFather](https://t.me/BotFather) |
| `TELEGRAM_CHAT_ID` | Your chat or channel ID |

If left blank, notifications are written to the container log only.

---

## Monitoring

```bash
# Live container logs
docker compose logs -f ptos-ibkr

# Check signal state, cooldowns, and config
curl https://ptos.yourdomain.com/status

# Check open positions with equity
curl https://ptos.yourdomain.com/positions

# IB Gateway connectivity
curl https://ptos.yourdomain.com/health
```

---

## Important Notes

**Market hours:** The bot will reject buy/sell orders outside NYSE hours (Mon–Fri 09:30–16:00 ET). Signals received outside hours are still tracked — if the signal window hasn't expired by the time the market opens, the confirming trend webhook can still trigger a trade.

**IB Gateway session:** IB Gateway requires re-authentication approximately every 24 hours. The container handles this automatically, but occasionally a manual VNC login may be required after an update or unexpected disconnect.

**Single Gunicorn worker:** The container intentionally runs with `--workers=1`. The trailing stop monitor is a background thread started at startup — running multiple workers would start multiple monitors.

**PDT rule:** If your live account has less than $25,000 in equity, IBKR will apply the Pattern Day Trader rule, limiting you to 3 round-trip trades per rolling 5-day period on a margin account. Cash accounts are not subject to PDT but trades settle T+1, which can temporarily reduce buying power.

**Short selling:** `SELL_MODE=short` and `open_short` require a margin account. Attempting to short on a cash account will result in a rejected order from IBKR.

---

## Security

- **Never commit `.env`** — it is excluded by `.gitignore` and `.dockerignore`
- **`SECRET_TOKEN`** prevents unauthorised webhooks — use a long random string
- **Port 5005 is bound to `127.0.0.1`** — not reachable from the internet directly
- **All inbound traffic goes via Cloudflare Tunnel (HTTPS)** — the token is never sent in plaintext
- Use a **dedicated IBKR account** with only the funds you intend to trade

---

## Troubleshooting

**`ibkr_connected: false` on `/health`**
IB Gateway is not ready yet or needs a login. Connect via VNC (`your-server-ip:5900`) and log in. This is required on first start and after some automatic restarts.

**IB Gateway disconnects every ~24 hours**
This is normal — IBKR sessions expire. The `ib-gateway` container handles automatic re-login using your stored credentials. If it fails to reconnect, VNC in and log in manually. Check `docker compose logs ib-gateway` for detail.

**`429 Too Many Requests` on webhooks**
The rate limiter is working correctly — TradingView retries are being throttled. This is expected behaviour and not an error.

**Orders not placing outside market hours**
The bot intentionally blocks orders outside configured market hours (`MARKET_OPEN`/`MARKET_CLOSE`). Signals received outside hours are still tracked and will fire when the market reopens, provided the signal window (`WINDOW_SECONDS`) hasn't expired.

**`Insufficient buying power` error**
Your cash balance is too low for the configured `POSITION_SIZE_PCT`. Either lower the percentage or add funds. Check `/positions` for current equity.

**`Already long X` error on trend-up**
A buy was attempted but a position is already open in that ticker. The bot correctly ignores the duplicate signal.

**Paired ETF: bot not rotating back to bull**
After rotating to the bear ETF the tracker's `in_position` is `False`. This is intentional — a new confirmed buy signal (arm + trend-up) is required to rotate back. Check `/status` to see the armed state.

**`docker compose up` fails to find `ib-gateway` service**
Ensure you're running from the `ptos-ibkr` directory where `docker-compose.yml` lives.

**Further reading**
- [ib_insync documentation](https://ib-insync.readthedocs.io/)
- [IB Gateway Docker image](https://github.com/gnzsnz/ib-gateway-docker)
- [IBKR API known limitations](https://ibkrcampus.com/ibkr-api-page/trader-workstation-api/)

---

## ⚠️ Disclaimer

This software is provided for educational and informational purposes only. It is not financial advice. Trading stocks involves significant risk of loss. Past performance is not indicative of future results. You are solely responsible for your trading decisions. The authors accept no liability for any losses incurred through use of this software. Never trade with funds you cannot afford to lose.

Use at your own risk.
