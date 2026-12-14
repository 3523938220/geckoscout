#!/usr/bin/env python3
"""
GeckoScout — AI Agent for Solana token analysis & alerts, powered by CoinGecko data.

Data sources (all free, no card, no payment):
  1. GeckoTerminal public API (CoinGecko's onchain DEX data, keyless)
       GET https://api.geckoterminal.com/api/v2/networks/solana/trending_pools
       GET https://api.geckoterminal.com/api/v2/networks/solana/new_pools
  2. CoinGecko API v3 (keyless, or free Demo key via env COINGECKO_API_KEY)
       GET https://api.coingecko.com/api/v3/simple/price?ids=solana,bitcoin&...
       Header (only if a Demo key is set): x-cg-demo-api-key: <key>
  3. Built-in simulated dataset (--demo) for offline judging / screenshots.
     Simulated numbers are clearly labelled and are NOT real market data.

Agent loop:  perceive (fetch pools) -> reason (score + alert rules)
             -> act (rank, warn, summarise) -> report (Markdown / JSON / LLM prompt)

Zero third-party dependencies: Python 3.10+ standard library only.
This tool is for research/education. It is not financial advice and never trades.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

GECKOTERMINAL_BASE = "https://api.geckoterminal.com/api/v2"
COINGECKO_BASE = "https://api.coingecko.com/api/v3"
USER_AGENT = "GeckoScout/1.0 (Superteam CoinGecko AI Agents hackathon demo)"


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass
class Pool:
    name: str                       # e.g. "BONK / SOL"
    address: str = ""
    dex: str = ""
    price_usd: float = 0.0
    change_m5: float = 0.0          # % price change, 5 min
    change_h1: float = 0.0          # % price change, 1 h
    change_h24: float = 0.0         # % price change, 24 h
    volume_h24_usd: float = 0.0
    liquidity_usd: float = 0.0      # reserve_in_usd
    fdv_usd: float = 0.0
    buys_h24: int = 0
    sells_h24: int = 0
    pool_age_hours: float | None = None
    source: str = "geckoterminal"

    @property
    def symbol(self) -> str:
        return self.name.split("/")[0].strip() or self.name

    @property
    def volume_liquidity_ratio(self) -> float:
        return self.volume_h24_usd / self.liquidity_usd if self.liquidity_usd > 0 else 0.0

    @property
    def buy_ratio(self) -> float:
        total = self.buys_h24 + self.sells_h24
        return self.buys_h24 / total if total else 0.5

    @property
    def fdv_liquidity_ratio(self) -> float:
        return self.fdv_usd / self.liquidity_usd if self.liquidity_usd > 0 and self.fdv_usd else 0.0


@dataclass
class Alert:
    level: str      # INFO | WATCH | WARNING | CRITICAL
    code: str
    message: str


@dataclass
class Analysis:
    pool: Pool
    score: float                    # 0-100 opportunity/quality score
    risk: str                       # LOW | MEDIUM | HIGH | EXTREME
    verdict: str
    reasons: list[str] = field(default_factory=list)
    alerts: list[Alert] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# HTTP (stdlib only, polite rate limiting, 429-aware)
# --------------------------------------------------------------------------- #
def http_get_json(url: str, headers: dict | None = None, timeout: int = 20) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RuntimeError(
                "HTTP 429 rate-limited (keyless free tier is ~5 calls/min per IP). "
                "Wait a minute, set a free Demo key in COINGECKO_API_KEY, or use --demo."
            ) from e
        raise RuntimeError(f"HTTP {e.code} from {urllib.parse.urlparse(url).netloc}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"Network error reaching {urllib.parse.urlparse(url).netloc}: {e}") from e


def _f(value, default: float = 0.0) -> float:
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def parse_geckoterminal(payload: dict) -> list[Pool]:
    """Parse GeckoTerminal JSON:API pool list into Pool objects."""
    pools: list[Pool] = []
    now = datetime.now(timezone.utc)
    for item in payload.get("data", []) or []:
        a = item.get("attributes", {}) or {}
        change = a.get("price_change_percentage", {}) or {}
        volume = a.get("volume_usd", {}) or {}
        txns = ((a.get("transactions", {}) or {}).get("h24", {}) or {})
        age_hours = None
        created = a.get("pool_created_at")
        if created:
            try:
                dt = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
                age_hours = max(0.0, (now - dt).total_seconds() / 3600)
            except ValueError:
                pass
        rel = item.get("relationships", {}) or {}
        dex = ((rel.get("dex", {}) or {}).get("data", {}) or {}).get("id", "")
        pools.append(Pool(
            name=a.get("name") or "UNKNOWN / SOL",
            address=a.get("address") or "",
            dex=dex,
            price_usd=_f(a.get("base_token_price_usd")),
            change_m5=_f(change.get("m5")),
            change_h1=_f(change.get("h1")),
            change_h24=_f(change.get("h24")),
            volume_h24_usd=_f(volume.get("h24")),
            liquidity_usd=_f(a.get("reserve_in_usd")),
            fdv_usd=_f(a.get("fdv_usd")),
            buys_h24=int(_f(txns.get("buys"))),
            sells_h24=int(_f(txns.get("sells"))),
            pool_age_hours=age_hours,
        ))
    return pools


def fetch_solana_pools(kind: str = "trending_pools", page: int = 1) -> list[Pool]:
    """kind: trending_pools | new_pools | pools"""
    url = f"{GECKOTERMINAL_BASE}/networks/solana/{kind}?page={page}"
    return parse_geckoterminal(http_get_json(url))


def fetch_market_context(api_key: str | None) -> dict:
    """CoinGecko /simple/price for SOL+BTC market context. Keyless or Demo key."""
    qs = urllib.parse.urlencode({
        "ids": "solana,bitcoin", "vs_currencies": "usd",
        "include_24hr_change": "true", "include_market_cap": "true",
    })
    headers = {"x-cg-demo-api-key": api_key} if api_key else {}
    return http_get_json(f"{COINGECKO_BASE}/simple/price?{qs}", headers=headers)


# --------------------------------------------------------------------------- #
# Simulated dataset (offline demo; numbers invented, clearly labelled)
# --------------------------------------------------------------------------- #
def demo_pools() -> list[Pool]:
    rows = [
        # name, price, m5, h1, h24, vol24, liq, fdv, buys, sells, age_h
        ("SOL / USDC",   172.40,   0.2,   1.1,   4.8,  95_000_000, 48_000_000, 88_000_000_000, 18200, 16900, 9000),
        ("JUP / SOL",      0.612,  0.6,   3.4,  12.6,   8_400_000,  3_900_000,    1_700_000_000,  5400,  4100, 7200),
        ("BONK / SOL",   0.0000214, 1.8,   6.2,  21.5,  12_600_000,  2_800_000,    1_500_000_000,  9800,  7600, 8000),
        ("WIF / SOL",      1.184,  -1.2,  -4.5, -18.9,   6_100_000,  1_950_000,    1_180_000_000,  3200,  5900, 6500),
        ("POPCAT / SOL",   0.842,   0.4,   2.0,   7.3,   2_300_000,  1_400_000,      825_000_000,  2100,  1800, 5000),
        ("MOONCAT / SOL",  0.00418, 9.6,  48.0, 212.0,   1_850_000,    118_000,       41_800_000,  6400,  2900, 5.5),
        ("RUGPULL / SOL",  0.000913, -14.0, -62.0, -91.0,   640_000,     21_000,        9_130_000,   410,  3900, 26),
        ("QUIET / SOL",    0.057,   0.0,   0.1,   0.6,      18_500,    920_000,       57_000_000,    96,    88, 3000),
    ]
    return [Pool(name=n, address=f"demo-{i:02d}", dex="raydium (simulated)",
                 price_usd=p, change_m5=m5, change_h1=h1, change_h24=h24,
                 volume_h24_usd=v, liquidity_usd=liq, fdv_usd=fdv,
                 buys_h24=b, sells_h24=s, pool_age_hours=age, source="simulated")
            for i, (n, p, m5, h1, h24, v, liq, fdv, b, s, age) in enumerate(rows)]


def demo_market_context() -> dict:
    return {"solana": {"usd": 172.40, "usd_24h_change": 4.8, "usd_market_cap": 88_000_000_000},
            "bitcoin": {"usd": 97_250, "usd_24h_change": 1.9, "usd_market_cap": 1_920_000_000_000},
            "_simulated": True}


# --------------------------------------------------------------------------- #
# Reasoning: scoring + alert rules
# --------------------------------------------------------------------------- #
def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def analyse(pool: Pool) -> Analysis:
    """Score 0-100 = momentum 30 + liquidity depth 25 + activity 20
    + buy pressure 15 + valuation sanity 10. Risk is assessed separately."""
    reasons: list[str] = []
    alerts: list[Alert] = []

    # Momentum (30): reward steady uptrend, punish vertical blow-offs
    momentum = _clamp(12 + pool.change_h1 * 0.9 + pool.change_h24 * 0.18, 0, 30)
    if pool.change_h1 > 25:
        momentum -= 6
        alerts.append(Alert("WARNING", "PARABOLIC",
                            f"1h +{pool.change_h1:.0f}% — parabolic move, late-entry / dump risk"))
    if pool.change_h1 < -15 or pool.change_h24 < -40:
        alerts.append(Alert("CRITICAL", "DUMP",
                            f"Sharp drop (1h {pool.change_h1:+.0f}%, 24h {pool.change_h24:+.0f}%)"))
    if 2 <= pool.change_h1 <= 15 and pool.change_h24 > 0:
        reasons.append(f"healthy momentum (1h {pool.change_h1:+.1f}%, 24h {pool.change_h24:+.1f}%)")

    # Liquidity depth (25): log scale, $10k -> ~4, $100k -> ~11, $1M -> ~18, $10M+ -> 25
    liq_score = _clamp((math.log10(pool.liquidity_usd) - 3.4) * 7.2, 0, 25) if pool.liquidity_usd > 0 else 0
    if pool.liquidity_usd < 30_000:
        alerts.append(Alert("CRITICAL", "LOW_LIQUIDITY",
                            f"Liquidity only ${pool.liquidity_usd:,.0f} — slippage / rug risk, exit may be impossible"))
    elif pool.liquidity_usd < 150_000:
        alerts.append(Alert("WARNING", "THIN_LIQUIDITY",
                            f"Thin liquidity ${pool.liquidity_usd:,.0f} — size positions carefully"))
    else:
        reasons.append(f"deep liquidity ${pool.liquidity_usd:,.0f}")

    # Activity (20): volume vs liquidity turnover
    vlr = pool.volume_liquidity_ratio
    activity = _clamp(vlr * 5.0, 0, 20)
    if vlr > 6:
        alerts.append(Alert("WATCH", "VOLUME_SPIKE",
                            f"24h volume is {vlr:.1f}x liquidity — unusual turnover, check for wash trading / news"))
    elif vlr >= 0.8:
        reasons.append(f"active trading (volume/liquidity {vlr:.1f}x)")

    # Buy pressure (15)
    buy_score = _clamp((pool.buy_ratio - 0.35) / 0.4, 0, 1) * 15
    if pool.buy_ratio < 0.38 and (pool.buys_h24 + pool.sells_h24) > 200:
        alerts.append(Alert("WARNING", "SELL_PRESSURE",
                            f"Sellers dominate: {pool.sells_h24:,} sells vs {pool.buys_h24:,} buys (24h)"))
    elif pool.buy_ratio > 0.58:
        reasons.append(f"buyers in control ({pool.buy_ratio:.0%} of 24h trades are buys)")

    # Valuation sanity (10): FDV far above *thin* liquidity = fragile.
    # (For deep-liquidity majors FDV/single-pool is naturally huge — not a signal.)
    fdr = pool.fdv_liquidity_ratio
    valuation = 10.0 if fdr == 0 else _clamp(10 - math.log10(max(fdr, 1)) * 3.2, 0, 10)
    if pool.liquidity_usd >= 1_000_000:
        valuation = max(valuation, 6.0)
    if fdr > 250 and pool.liquidity_usd < 1_000_000:
        alerts.append(Alert("WARNING", "FDV_FRAGILE",
                            f"FDV is {fdr:,.0f}x pool liquidity — tiny sell flow can crater price"))

    # Pool age risk
    if pool.pool_age_hours is not None and pool.pool_age_hours < 24:
        alerts.append(Alert("WARNING", "NEW_POOL",
                            f"Pool is only {pool.pool_age_hours:.1f}h old — unproven, highest rug-risk window"))

    raw = momentum + liq_score + activity + buy_score + valuation
    penalty = sum(8 if a.level == "CRITICAL" else 3 if a.level == "WARNING" else 0 for a in alerts)
    score = round(_clamp(raw - penalty, 0, 100), 1)

    critical = sum(1 for a in alerts if a.level == "CRITICAL")
    warnings = sum(1 for a in alerts if a.level == "WARNING")
    if critical >= 2 or (critical and score < 35):
        risk = "EXTREME"
    elif critical or warnings >= 2:
        risk = "HIGH"
    elif warnings == 1 or score < 50:
        risk = "MEDIUM"
    else:
        risk = "LOW"

    if risk in ("EXTREME", "HIGH") and score < 45:
        verdict = "AVOID — risk outweighs signal"
    elif score >= 70 and risk in ("LOW", "MEDIUM"):
        verdict = "STRONG — worth a closer look"
    elif score >= 55:
        verdict = "WATCH — decent signal, confirm before acting"
    elif score >= 40:
        verdict = "NEUTRAL — no clear edge"
    else:
        verdict = "WEAK — poor momentum/liquidity profile"
    if not reasons:
        reasons.append("no strong positive signals detected")
    return Analysis(pool=pool, score=score, risk=risk, verdict=verdict,
                    reasons=reasons, alerts=alerts)


def analyse_all(pools: list[Pool]) -> list[Analysis]:
    return sorted((analyse(p) for p in pools), key=lambda a: a.score, reverse=True)


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def fmt_usd(x: float) -> str:
    if x >= 1e9: return f"${x/1e9:.2f}B"
    if x >= 1e6: return f"${x/1e6:.2f}M"
    if x >= 1e3: return f"${x/1e3:.1f}K"
    return f"${x:,.2f}"


def fmt_price(x: float) -> str:
    return f"${x:,.4f}" if x >= 0.01 else f"${x:.8f}".rstrip("0")


LEVEL_ICON = {"INFO": "ℹ️", "WATCH": "👀", "WARNING": "⚠️", "CRITICAL": "🚨"}


def render_markdown(results: list[Analysis], context: dict, mode: str) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"# 🦎 GeckoScout — Solana Token Agent Report",
             f"\n_Generated {now} · mode: **{mode}** · data: CoinGecko / GeckoTerminal_\n"]
    if context:
        sol, btc = context.get("solana", {}), context.get("bitcoin", {})
        if sol:
            lines.append(f"**Market context:** SOL {fmt_price(_f(sol.get('usd')))} "
                         f"({_f(sol.get('usd_24h_change')):+.1f}% 24h) · "
                         f"BTC {fmt_price(_f(btc.get('usd')))} ({_f(btc.get('usd_24h_change')):+.1f}% 24h)\n")
    if mode.startswith("SIMULATED"):
        lines.append("> ⚠️ **Simulated data** — numbers are invented for offline demo, not real prices.\n")

    lines += ["## Ranking", "",
              "| # | Pool | Price | 1h | 24h | Volume 24h | Liquidity | Score | Risk | Verdict |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for i, a in enumerate(results, 1):
        p = a.pool
        lines.append(f"| {i} | {p.name} | {fmt_price(p.price_usd)} | {p.change_h1:+.1f}% | "
                     f"{p.change_h24:+.1f}% | {fmt_usd(p.volume_h24_usd)} | {fmt_usd(p.liquidity_usd)} | "
                     f"**{a.score:.0f}** | {a.risk} | {a.verdict} |")

    all_alerts = [(a.pool.symbol, al) for a in results for al in a.alerts]
    lines += ["", f"## Alerts ({len(all_alerts)})", ""]
    if all_alerts:
        order = {"CRITICAL": 0, "WARNING": 1, "WATCH": 2, "INFO": 3}
        for sym, al in sorted(all_alerts, key=lambda t: order[t[1].level]):
            lines.append(f"- {LEVEL_ICON[al.level]} **[{al.level}] {sym} · {al.code}** — {al.message}")
    else:
        lines.append("- No alerts triggered.")

    lines += ["", "## Agent reasoning (top 3)", ""]
    for a in results[:3]:
        lines.append(f"### {a.pool.name} — score {a.score:.0f}/100, risk {a.risk}")
        lines.append(f"- Verdict: **{a.verdict}**")
        for r in a.reasons:
            lines.append(f"- ✅ {r}")
        for al in a.alerts:
            lines.append(f"- {LEVEL_ICON[al.level]} {al.message}")
        lines.append("")

    lines.append("---\n_Data by CoinGecko / GeckoTerminal. Research tool only — not financial advice. "
                 "The agent never connects a wallet and never trades._")
    return "\n".join(lines)


def render_json(results: list[Analysis], context: dict, mode: str) -> str:
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "market_context": context,
        "results": [{
            "pool": asdict(a.pool), "score": a.score, "risk": a.risk,
            "verdict": a.verdict, "reasons": a.reasons,
            "alerts": [asdict(al) for al in a.alerts],
        } for a in results],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def render_llm_prompt(results: list[Analysis], context: dict, mode: str) -> str:
    """Prompt you can paste into any LLM to get a narrative brief (no LLM key needed here)."""
    return ("You are a Solana market analyst. Using ONLY the data below (CoinGecko/GeckoTerminal, "
            f"mode={mode}), write a 150-word brief: (1) overall market mood, (2) top opportunity "
            "and why, (3) biggest risk to avoid. Do not invent numbers. Not financial advice.\n\n"
            + render_json(results, context, mode))


# --------------------------------------------------------------------------- #
# Agent entry point
# --------------------------------------------------------------------------- #
def run_once(args) -> tuple[list[Analysis], dict, str]:
    if args.demo:
        pools, context, mode = demo_pools(), demo_market_context(), "SIMULATED (offline demo)"
    else:
        pools = fetch_solana_pools(args.source, page=1)
        if args.source != "new_pools" and args.include_new:
            time.sleep(13)  # stay polite on the keyless ~5 calls/min budget
            pools += fetch_solana_pools("new_pools", page=1)
        # de-dupe by address/name, keep first
        seen, uniq = set(), []
        for p in pools:
            key = p.address or p.name
            if key not in seen:
                seen.add(key); uniq.append(p)
        pools = uniq
        mode = "LIVE keyless (GeckoTerminal + CoinGecko)"
        context = {}
        try:
            context = fetch_market_context(os.environ.get("COINGECKO_API_KEY") or None)
            if os.environ.get("COINGECKO_API_KEY"):
                mode = "LIVE (GeckoTerminal keyless + CoinGecko Demo key)"
        except RuntimeError as e:
            print(f"[warn] market context unavailable: {e}", file=sys.stderr)
    if args.limit:
        pools = pools[: args.limit]
    results = analyse_all(pools)
    if args.min_score:
        results = [a for a in results if a.score >= args.min_score]
    return results, context, mode


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="GeckoScout — CoinGecko-powered Solana token analysis agent")
    ap.add_argument("--demo", action="store_true", help="offline simulated data (no network, no key)")
    ap.add_argument("--source", choices=["trending_pools", "new_pools", "pools"],
                    default="trending_pools", help="GeckoTerminal Solana endpoint (live mode)")
    ap.add_argument("--include-new", action="store_true", help="also scan newest pools (extra API call)")
    ap.add_argument("--limit", type=int, default=20, help="max pools to analyse")
    ap.add_argument("--min-score", type=float, default=0, help="only show pools scoring >= this")
    ap.add_argument("--format", choices=["markdown", "json", "prompt"], default="markdown")
    ap.add_argument("--output", help="also write the report to this file")
    ap.add_argument("--watch", type=int, metavar="SECONDS",
                    help="repeat every N seconds (>=60 recommended on free tier)")
    ap.add_argument("--iterations", type=int, default=0, help="watch iterations (0 = until Ctrl-C)")
    args = ap.parse_args(argv)

    iteration = 0
    while True:
        iteration += 1
        try:
            results, context, mode = run_once(args)
        except RuntimeError as e:
            print(f"[error] {e}\nTip: retry later or run with --demo.", file=sys.stderr)
            return 1
        render = {"markdown": render_markdown, "json": render_json,
                  "prompt": render_llm_prompt}[args.format]
        report = render(results, context, mode)
        print(report)
        if args.output:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(report + "\n")
            print(f"\n[saved] {args.output}", file=sys.stderr)
        if not args.watch or (args.iterations and iteration >= args.iterations):
            return 0
        print(f"\n--- next scan in {args.watch}s (Ctrl-C to stop) ---\n", file=sys.stderr)
        time.sleep(args.watch)


if __name__ == "__main__":
    raise SystemExit(main())
