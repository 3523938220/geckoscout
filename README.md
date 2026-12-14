# 🦎 GeckoScout — AI Agent for Solana Token Analysis & Alerts

**CoinGecko AI Agents Hackathon (Superteam) submission**

GeckoScout is an autonomous agent that scans Solana DEX pools, scores every token,
raises risk alerts (rug / dump / thin-liquidity / sell-pressure), and writes a
ranked analyst report — powered entirely by **CoinGecko data** (CoinGecko API +
GeckoTerminal onchain DEX data).

```
perceive ──► reason ──► act ──► report
fetch pools  score +    rank &   Markdown / JSON /
(CoinGecko)  alert rules warn     LLM-ready prompt
```

## Why

Solana launches hundreds of pools a day. Humans can't watch them all, and raw
price charts don't tell you whether liquidity can actually absorb an exit.
GeckoScout turns CoinGecko's market + onchain data into a short, explainable
brief: *what's strong, what's dangerous, and why* — every verdict ships with
its reasons, never a black-box number.

## How CoinGecko data is used

| Source | Endpoint | What it feeds |
|---|---|---|
| **GeckoTerminal** (CoinGecko's onchain DEX API, keyless) | `GET /api/v2/networks/solana/trending_pools` | trending Solana pools: price, 5m/1h/24h change, volume, reserve (liquidity), FDV, buy/sell txns, pool age |
| **GeckoTerminal** | `GET /api/v2/networks/solana/new_pools` (`--include-new`) | brand-new launches — highest rug-risk window |
| **CoinGecko API v3** (keyless, or free Demo key) | `GET /api/v3/simple/price?ids=solana,bitcoin` | SOL/BTC market context for the report header |

No paid plan, no card, no wallet. The keyless free tier works out of the box
(~5 calls/min per IP — the agent self-throttles and handles HTTP 429 with a
clear message). If you have a free CoinGecko **Demo** key, set
`COINGECKO_API_KEY` and it is sent as the `x-cg-demo-api-key` header for a
higher rate limit. Keys are read from the environment only, never logged.

## Scoring model (0–100, fully explainable)

| Component | Weight | Signal |
|---|---|---|
| Momentum | 30 | 1h + 24h price change; parabolic blow-offs (>+25%/1h) are penalised |
| Liquidity depth | 25 | log-scale reserve in USD |
| Activity | 20 | 24h volume / liquidity turnover |
| Buy pressure | 15 | buys ÷ (buys + sells), 24h |
| Valuation sanity | 10 | FDV vs pool liquidity (only flagged when liquidity is thin) |

Warning/critical alerts deduct points. Risk is graded separately
(`LOW / MEDIUM / HIGH / EXTREME`) so a hot-but-dangerous pool can score high
*and* carry a `HIGH` risk flag — the agent never hides risk behind a score.

### Alert rules

- 🚨 `DUMP` — 1h < −15% or 24h < −40%
- 🚨 `LOW_LIQUIDITY` — reserve < $30K (exit may be impossible)
- ⚠️ `PARABOLIC` — 1h > +25% (late-entry risk)
- ⚠️ `THIN_LIQUIDITY` — reserve < $150K
- ⚠️ `SELL_PRESSURE` — <38% of 24h trades are buys
- ⚠️ `FDV_FRAGILE` — FDV > 250× thin pool liquidity
- ⚠️ `NEW_POOL` — pool < 24h old
- 👀 `VOLUME_SPIKE` — 24h volume > 6× liquidity (wash-trading check)

## Quick start

Zero dependencies — Python 3.10+ standard library only.

```bash
# 1) Offline demo (simulated data, clearly labelled — no network, no key)
python3 agent.py --demo

# 2) Live Solana scan (keyless free tier)
python3 agent.py

# 3) Live + newest launches, only decent scores, save report
python3 agent.py --include-new --min-score 55 --output report.md

# 4) Machine-readable output / LLM brief prompt
python3 agent.py --format json
python3 agent.py --format prompt   # paste into any LLM for a narrative brief

# 5) Watch mode — rescan every 5 minutes
python3 agent.py --watch 300

# Optional: free CoinGecko Demo key for higher limits
export COINGECKO_API_KEY=CG-xxxxxxxxxxxx
python3 agent.py

# Tests
python3 -m unittest discover -s tests -v
```

See [`sample_output.md`](sample_output.md) for a full example report and
[`DEMO.md`](DEMO.md) for a 2-minute demo script.

## Project layout

```
agent.py            # the agent: fetch → score → alert → report (single file)
tests/test_agent.py # 7 unit tests: scoring, alert rules, API parsing, rendering
sample_output.md    # example report (simulated data)
DEMO.md             # demo script + submission checklist (中文)
.env.example        # optional Demo key placeholder
```

## Safety & honesty

- **Read-only.** Never connects a wallet, never signs, never trades.
- **Not financial advice.** Scores are heuristics over public data; DYOR.
- **Simulated data is labelled.** `--demo` numbers are invented for offline
  judging and say so in the report header. Live mode uses real CoinGecko /
  GeckoTerminal data.
- **Free tier only.** No card, no payment, polite rate limiting, 429-aware.
- Data attribution: CoinGecko / GeckoTerminal, per their API terms.

## Roadmap

- Telegram/Discord alert push on `CRITICAL` events
- OHLCV-based momentum (GeckoTerminal candles) + holder-concentration checks
- Watchlist mode: track specific token addresses with stateful change alerts
- Backtest harness for the scoring weights against historical pool snapshots
