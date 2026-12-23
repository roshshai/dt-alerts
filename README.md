# "10X small account" guide alerts → Telegram

Coded from the 3 strategies in the *10X Your Small Account in 30 Days* guide, for gold, silver, Bitcoin,
Nifty 50 and Sensex. Separate repository and Telegram bot from the TPC, EMA 9/15 and ICT alerts.

> Educational tool only, not financial advice. **Do not use the guide's 20% risk per trade.** In the backtest,
> 20% risk wiped out the account with every strategy, including the profitable ones. Risk 1–2% per trade.

## Backtest (Dec 2026, costs included)
| Strategy | 15m | 1H | 4H |
|---|---|---|---|
| FVG pullback (gap ≥ 1 ATR) | +0.02R/trade | +0.05R | **+0.21R, 180 trades, all 4 assets positive** |
| Trendline breakout + retest | −0.12 to −0.48R | **+0.19R, 94 trades, 3/4 assets** | +0.17R (31 trades) |
| Volume reversal | −0.25 to −0.50R | −0.10 to +0.14R | about 0R |

Profit/loss by target, default setups (about 2 years):

| Setup | 1:1 | 1:2 | 1:3 |
|---|---|---|---|
| FVG pullback 4H | 139 profit / 91 loss (60%), +35.9R | 82 / 127 (39%), +25.4R | 57 / 123 (32%), +38.2R |
| Trendline breakout 1H | 65 / 30 (68%), +14.9R | 44 / 50 (47%), +17.8R | 33 / 61 (35%), +17.8R |

Defaults: **FVG pullback on 4H** and **trendline breakout on 1H**. Volume reversal is off (and needs volume
data, which Yahoo doesn't have for Nifty/Sensex).

## Rules as coded
- **FVG pullback:** trend = close vs 50 EMA. A fair value gap at least 1 ATR tall in the trend direction →
  limit at the near edge of the gap; stop 0.1 ATR beyond the far edge; targets 1R, 2R, 3R. Valid 20 candles.
- **Trendline breakout:** 3 falling swing highs (or rising swing lows) on one line; first close beyond it must
  clear it by ≥ 0.5 ATR → limit on the retest (0.2 ATR beyond the line); stop 0.5 ATR on the other side; targets 1R, 2R, 3R.
- **Volume reversal (optional):** volume oscillator (5/10) > 30%, drops below 0, crosses back above 0 as price
  breaks the previous candle → enter next open against the old trend; stop at the 5-candle swing; targets 1R, 2R, 3R.

## Messages
- **BUY/SELL LIMIT:** entry, stop, targets **1:1, 1:2 and 1:3**, valid-until time.
- **CANCELLED:** remove the limit.
- **FILLED:** actual entry, stop and the three targets from the fill price.
- **TARGET 1:1 HIT / TARGET 1:2 HIT:** if you trade that plan, close here. The alert keeps following the trade with the stop unchanged.
- **EXIT:** at the stop or the 1:3 target, with the result for each plan (e.g. 1:1 +1R, 1:2 −1R, 1:3 −1R).
- **Daily check-in:** active trades and running profit/loss count for each plan.
Gold and silver alerts include spot XAUUSD/XAGUSD levels.

## Setup
1. New Telegram bot with @BotFather; press **Start** in it.
2. New public repository `dt-alerts`: upload `dt_alerts.py`, `requirements.txt`, `README.md`.
3. **Add file → Create new file** `.github/workflows/dt-alerts.yml`, paste its contents.
4. Secrets: `TELEGRAM_TOKEN` (new bot) and `TELEGRAM_CHAT_ID`.
5. **Actions → 10X guide alerts → Run workflow** → you should get "10X-guide alerts started".
6. Add `dt-alerts` to your `cron-trigger` GitHub token; new cron-job.org job every 5 minutes:
   `https://api.github.com/repos/<your-username>/dt-alerts/actions/workflows/dt-alerts.yml/dispatches`

## Options
Repository variable `DT_SETUPS`, e.g. `fvg:4h,trendline:1h,fvg:1h,volume:1h` (timeframes: 15m, 1h, 4h).
