"""Market View: prices with history for the display's financial panel and the assistant.

Three free sources, no API keys:

* **Cuba** (default for currencies): https://cubausdrateapi.5-l.cc, which tracks elTOQUE's informal
  (street) rate in CUP for USD, EUR, MLC, CAD, MXN, ZELLE, CLA, GBP, CHF, DKK, JPY, NOK, SEK, AUD,
  CNY and PAB, the official bank table (BPA, BANDEC, BANMET, CADECA…) and its history.
* **Crypto**: CoinGecko (price, 24 h change and volume, history at 5-minute to daily resolution).
* **Forex** (two currencies, neither CUP): Frankfurter, the European Central Bank's daily rates.

``MarketService.panel()`` returns what the display draws (price, change, series, yesterday's point,
highlights, stats) and ``summary()`` the facts the assistant says out loud.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math
import re
import time
import unicodedata
import uuid
from typing import Any

import httpx

log = logging.getLogger("lumi.markets")

CUBA_API = "https://cubausdrateapi.5-l.cc"
COINGECKO = "https://api.coingecko.com/api/v3"
FRANKFURTER = "https://api.frankfurter.dev/v1"
TIMEOUT_S = 12
MAX_POINTS = 160
RANGES = ("1h", "24h", "7d", "1m", "1y")
RANGE_DAYS = {"1h": 1, "24h": 1, "7d": 7, "1m": 30, "1y": 365}

CUBA_CODES = ("USD", "EUR", "MLC", "CAD", "MXN", "ZELLE", "CLA", "GBP", "CHF", "DKK", "JPY", "NOK", "SEK", "AUD", "CNY", "PAB")
CRYPTO: dict[str, tuple[str, str]] = {
    "BTC": ("bitcoin", "Bitcoin"), "ETH": ("ethereum", "Ethereum"), "SOL": ("solana", "Solana"), "XRP": ("ripple", "XRP"),
    "DOGE": ("dogecoin", "Dogecoin"), "ADA": ("cardano", "Cardano"), "BNB": ("binancecoin", "BNB"), "USDT": ("tether", "Tether"),
    "USDC": ("usd-coin", "USD Coin"), "LTC": ("litecoin", "Litecoin"), "TRX": ("tron", "TRON"), "DOT": ("polkadot", "Polkadot"),
    "AVAX": ("avalanche-2", "Avalanche"), "LINK": ("chainlink", "Chainlink"), "TON": ("the-open-network", "Toncoin"),
    "SHIB": ("shiba-inu", "Shiba Inu"), "XLM": ("stellar", "Stellar"), "BCH": ("bitcoin-cash", "Bitcoin Cash"),
    "XMR": ("monero", "Monero"), "PEPE": ("pepe", "Pepe"),
}
# Spoken names -> codes (folded: lower case, no accents).
ALIASES: dict[str, str] = {
    "bitcoin": "BTC", "bitcoins": "BTC", "ether": "ETH", "ethereum": "ETH", "solana": "SOL", "ripple": "XRP", "dogecoin": "DOGE",
    "doge": "DOGE", "cardano": "ADA", "binance": "BNB", "tether": "USDT", "litecoin": "LTC", "tron": "TRX", "polkadot": "DOT",
    "avalanche": "AVAX", "chainlink": "LINK", "toncoin": "TON", "shiba": "SHIB", "shiba inu": "SHIB", "stellar": "XLM",
    "monero": "XMR", "dolar": "USD", "dolares": "USD", "dollar": "USD", "dollars": "USD", "usd": "USD", "euro": "EUR",
    "euros": "EUR", "mlc": "MLC", "peso cubano": "CUP", "pesos cubanos": "CUP", "cup": "CUP", "peso": "CUP", "pesos": "CUP",
    "libra": "GBP", "libras": "GBP", "pound": "GBP", "yen": "JPY", "yenes": "JPY", "yuan": "CNY", "peso mexicano": "MXN",
    "pesos mexicanos": "MXN", "dolar canadiense": "CAD", "canadian dollar": "CAD", "dolar australiano": "AUD",
    "franco suizo": "CHF", "swiss franc": "CHF", "zelle": "ZELLE", "clasica": "CLA", "tarjeta clasica": "CLA",
    "balboa": "PAB", "corona danesa": "DKK", "corona noruega": "NOK", "corona sueca": "SEK", "real": "BRL", "reales": "BRL",
}
FIAT_NAMES = {
    "USD": ("Dólar estadounidense", "US Dollar"), "EUR": ("Euro", "Euro"), "MLC": ("MLC", "MLC"), "CUP": ("Peso cubano", "Cuban peso"),
    "GBP": ("Libra esterlina", "British pound"), "JPY": ("Yen japonés", "Japanese yen"), "CNY": ("Yuan chino", "Chinese yuan"),
    "MXN": ("Peso mexicano", "Mexican peso"), "CAD": ("Dólar canadiense", "Canadian dollar"), "AUD": ("Dólar australiano", "Australian dollar"),
    "CHF": ("Franco suizo", "Swiss franc"), "BRL": ("Real brasileño", "Brazilian real"),
}
SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "¥"}


class MarketError(RuntimeError):
    pass


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return re.sub(r"\s+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip(" .?¿!¡")


def resolve(asset: str) -> str:
    """"bitcoin" -> BTC, "dólar" -> USD, "USD/CUP" -> USD; unknown codes are kept upper case."""
    folded = _fold(asset)
    if folded in ALIASES:
        return ALIASES[folded]
    code = re.sub(r"[^A-Za-z]", "", asset).upper()
    if code in CRYPTO or code in CUBA_CODES or code in FIAT_NAMES or code == "CUP":
        return code
    for name, c in sorted(ALIASES.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(name)}\b", folded):
            return c
    return code


def plan(asset: str, quote: str | None = None, market: str | None = None) -> dict[str, str]:
    """Which source and pair a request means. Currencies go to the Cuban market unless another quote is named."""
    if "cuba" in _fold(f"{asset} {quote or ''}"):
        market = market or "cuba"
    pair = re.split(r"\s*/\s*|\s+(?:vs\.?|versus|contra|frente al?|en|in|to)\s+", asset.strip(), maxsplit=1)
    code = resolve(pair[0])
    q = resolve(quote) if quote else (resolve(pair[1]) if len(pair) > 1 else "")
    if q not in CRYPTO and q not in FIAT_NAMES and q not in CUBA_CODES and q != "CUP":
        q = ""
    if code in CRYPTO and market != "cuba":
        return {"market": "crypto", "code": code, "quote": q if q in ("USD", "EUR", "GBP", "JPY", "MXN", "CAD", "AUD", "CHF", "BRL") else "USD"}
    if code == "CUP" and q and q != "CUP":  # "el peso cubano frente al dólar": the dollar's rate in CUP
        code, q = q, "CUP"
    if market == "forex" or (q and q != "CUP" and code != "MLC"):
        if not q or q == code:
            q = "EUR" if code == "USD" else "USD"
        return {"market": "forex", "code": code, "quote": q}
    if code in CUBA_CODES:
        return {"market": "cuba", "code": code, "quote": "CUP"}
    raise MarketError(f"I don't know the asset {asset!r}")


def _downsample(points: list[tuple[float, float]], n: int = MAX_POINTS) -> list[tuple[float, float]]:
    if len(points) <= n:
        return points
    step = (len(points) - 1) / (n - 1)
    return [points[round(i * step)] for i in range(n)]


_MONTHS_ES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def _parse_day(date: str | None) -> dt.datetime | None:
    """"2026-12-15" -> that day (UTC midnight); anything else -> None."""
    if not date:
        return None
    try:
        d = dt.date.fromisoformat(str(date).strip()[:10])
    except ValueError:
        return None
    return dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc)


def range_label(rng: str, lang: str) -> str:
    es = lang == "es"
    return {"1h": "1 h", "24h": "24 h", "7d": "7 días" if es else "7 days", "1m": "1 mes" if es else "1 month",
            "1y": "1 año" if es else "1 year"}.get(rng, rng)


def _despike(points: list[tuple[float, float]], tolerance: float = 0.3) -> list[tuple[float, float]]:
    """Drop isolated readings far from their neighbours (bad daily medians in the Cuban history)."""
    if len(points) < 5:
        return points
    out = []
    for i, p in enumerate(points):
        near = sorted(v for _, v in points[max(0, i - 3):i + 4])
        median = near[len(near) // 2]
        if median and abs(p[1] - median) / median <= tolerance:
            out.append(p)
    return out or points


def _pct(now: float, then: float | None) -> float | None:
    return None if not then else (now - then) / then * 100


def _closest(points: list[tuple[float, float]], at_ms: float) -> tuple[float, float] | None:
    return min(points, key=lambda p: abs(p[0] - at_ms)) if points else None


def trend(points: list[tuple[float, float]], lang: str) -> dict[str, Any]:
    """Direction, change, volatility and the notable points of a series (for "analiza la tendencia")."""
    es = lang == "es"
    if len(points) < 2:
        return {"direction": "flat", "highlights": []}
    values = [v for _, v in points]
    first, last = values[0], values[-1]
    hi = max(points, key=lambda p: p[1])
    lo = min(points, key=lambda p: p[1])
    jumps = [(points[i][0], points[i][1], points[i][1] - points[i - 1][1]) for i in range(1, len(points))]
    up = max(jumps, key=lambda j: j[2])
    down = min(jumps, key=lambda j: j[2])
    n = len(values)
    xs = range(n)
    mx, my = (n - 1) / 2, sum(values) / n
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, values)) / max(1e-9, sum((x - mx) ** 2 for x in xs))
    rets = [(values[i] - values[i - 1]) / values[i - 1] for i in range(1, n) if values[i - 1]]
    vol = (sum(r * r for r in rets) / len(rets)) ** 0.5 * 100 if rets else 0
    change = _pct(last, first) or 0
    direction = "up" if change > 0.25 else "down" if change < -0.25 else "flat"
    highlights = [{"t": hi[0], "v": hi[1], "label": "Máximo" if es else "High"},
                  {"t": lo[0], "v": lo[1], "label": "Mínimo" if es else "Low"}]
    if up[2] > 0 and up[0] not in (hi[0], lo[0]):
        highlights.append({"t": up[0], "v": up[1], "label": "Mayor subida" if es else "Biggest rise"})
    if down[2] < 0 and down[0] not in (hi[0], lo[0]):
        highlights.append({"t": down[0], "v": down[1], "label": "Mayor caída" if es else "Biggest drop"})
    highlights.sort(key=lambda h: h["t"])
    return {"direction": direction, "change_pct": round(change, 2), "slope_per_point": slope,
            "volatility_pct": round(vol, 2), "start": first, "end": last, "high": hi[1], "high_at": hi[0],
            "low": lo[1], "low_at": lo[0], "biggest_rise": up[2], "biggest_drop": down[2], "highlights": highlights}


class MarketService:
    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, Any]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def _get(self, url: str, params: dict[str, Any] | None = None, ttl: float = 60) -> Any:
        key = url + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        async with self._locks.setdefault(key, asyncio.Lock()):
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
            try:
                async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=True,
                                             headers={"Accept": "application/json", "User-Agent": "Lumi/1.0"}) as client:
                    resp = await client.get(url, params=params)
                resp.raise_for_status()
                data = resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                if hit:  # a source hiccup: keep showing the last good answer
                    log.warning("market source %s failed, using cached data: %s", url, exc)
                    return hit[1]
                raise MarketError(f"The market data source didn't answer: {exc}") from exc
            self._cache[key] = (time.time(), data)
            return data

    # ------------------------------------------------------------------ sources
    async def _crypto(self, code: str, quote: str, rng: str, lang: str) -> dict[str, Any]:
        cid, name = CRYPTO[code]
        vs = quote.lower()
        days = RANGE_DAYS[rng]
        simple, chart, day = await asyncio.gather(
            self._get(f"{COINGECKO}/simple/price", {"ids": cid, "vs_currencies": vs, "include_24hr_change": "true",
                                                     "include_24hr_vol": "true", "include_market_cap": "true",
                                                     "include_last_updated_at": "true"}, ttl=45),
            self._get(f"{COINGECKO}/coins/{cid}/market_chart", {"vs_currency": vs, "days": days}, ttl=120 if days == 1 else 900),
            self._get(f"{COINGECKO}/coins/{cid}/market_chart", {"vs_currency": vs, "days": 1}, ttl=120),
        )
        info = simple.get(cid) or {}
        series = [(float(t), float(v)) for t, v in chart.get("prices") or []]
        if rng == "1h" and series:
            series = [p for p in series if p[0] >= series[-1][0] - 3_600_000] or series[-2:]
        if not info.get(vs) and not series:
            raise MarketError(f"No price for {name}")
        price = float(info.get(vs) or series[-1][1])
        day_series = [(float(t), float(v)) for t, v in day.get("prices") or []]
        now_ms = time.time() * 1000
        yesterday = _closest(day_series, now_ms - 86_400_000)
        es = lang == "es"
        stats = [
            {"label": ("Máx. " if es else "High ") + range_label(rng, lang),
             "value": max(v for _, v in series) if series else price, "format": "price"},
            {"label": ("Mín. " if es else "Low ") + range_label(rng, lang),
             "value": min(v for _, v in series) if series else price, "format": "price"},
        ]
        if info.get(f"{vs}_24h_vol"):
            stats.append({"label": "Volumen 24 h" if es else "Volume 24h", "value": info[f"{vs}_24h_vol"], "format": "compact"})
        if info.get(f"{vs}_market_cap"):
            stats.append({"label": "Capitalización" if es else "Market cap", "value": info[f"{vs}_market_cap"], "format": "compact"})
        return {"market": "crypto", "code": code, "quote": quote, "name": name, "pair": f"{code}/{quote}", "price": price,
                "change_24h_pct": info.get(f"{vs}_24h_change"), "yesterday": yesterday, "series": series, "stats": stats,
                "source": "CoinGecko", "updated": dt.datetime.fromtimestamp(info.get("last_updated_at") or time.time(), dt.timezone.utc).isoformat(),
                "ranges": list(RANGES)}

    async def _cuba(self, code: str, rng: str, lang: str) -> dict[str, Any]:
        es = lang == "es"
        if rng == "1h":
            rng = "24h"
        days = {"24h": 2, "7d": 7, "1m": 30, "1y": 365}[rng]
        rates, hist = await asyncio.gather(
            self._get(f"{CUBA_API}/api/v2/rates", ttl=600),
            self._get(f"{CUBA_API}/api/v2/history/{code}", {"days": days}, ttl=900),
        )
        rate = next((r for r in rates.get("rates") or [] if r.get("code") == code), None)
        if not rate:
            raise MarketError(f"elTOQUE has no rate for {code}")
        informal = rate.get("informal") or {}
        price = informal.get("cup")
        series: list[tuple[float, float]] = []
        for p in hist.get("points") or []:
            if p.get("informal_cup") is not None:
                series.append((dt.datetime.fromisoformat(p["recorded_at"]).timestamp() * 1000, float(p["informal_cup"])))
        series = _despike(sorted(series))
        if price is None:
            if not series:
                raise MarketError(f"No informal rate for {code} right now")
            price = series[-1][1]
        price = float(price)
        change = informal.get("change_vs_yesterday_cup")
        scraped = rate.get("scraped_at")
        now_ms = dt.datetime.fromisoformat(scraped).timestamp() * 1000 if scraped else time.time() * 1000
        yesterday = (now_ms - 86_400_000, price - float(change)) if change is not None else _closest(series, now_ms - 86_400_000)
        if series and series[-1][0] < now_ms - 60_000:
            series.append((now_ms, price))
        name_es, name_en = rate.get("name_es") or code, rate.get("name_en") or code
        stats: list[dict[str, Any]] = []
        if series:
            stats += [{"label": ("Máx. " if es else "High ") + range_label(rng, lang), "value": max(v for _, v in series), "format": "price"},
                      {"label": ("Mín. " if es else "Low ") + range_label(rng, lang), "value": min(v for _, v in series), "format": "price"}]
        banks = rate.get("formal") or {}
        cadeca = banks.get("CADECA Casas de cambio")
        if cadeca:
            stats.append({"label": "CADECA compra / venta" if es else "CADECA buy / sell",
                          "value": f"{cadeca['compra']:g} / {cadeca['venta']:g}", "format": "text"})
        bank = banks.get("BPA") or banks.get("BANDEC")
        if bank:
            stats.append({"label": "Banco oficial (venta)" if es else "Official bank (sell)", "value": bank["venta"], "format": "price"})
        conv = informal.get("conversions") or {}
        return {"market": "cuba", "code": code, "quote": "CUP", "name": name_es if es else name_en, "pair": f"{code}/CUP",
                "price": price, "change_abs_day": change, "yesterday": yesterday, "series": series, "stats": stats,
                "banks": banks, "conversions": conv,
                "source": "elTOQUE · " + ("tasa informal" if es else "informal rate"),
                "source_label": rate.get("source_updated_label"), "updated": scraped,
                "ranges": ["24h", "7d", "1m", "1y"], "range_used": rng}

    async def _forex(self, code: str, quote: str, rng: str, lang: str) -> dict[str, Any]:
        es = lang == "es"
        if rng in ("1h", "24h"):
            rng = "7d"
        days = RANGE_DAYS[rng]
        start = (dt.date.today() - dt.timedelta(days=days + 4)).isoformat()
        latest, hist = await asyncio.gather(
            self._get(f"{FRANKFURTER}/latest", {"from": code, "to": quote}, ttl=3600),
            self._get(f"{FRANKFURTER}/{start}..", {"from": code, "to": quote}, ttl=3600),
        )
        if quote not in (latest.get("rates") or {}):
            raise MarketError(f"No official rate for {code}/{quote}")
        price = float(latest["rates"][quote])
        series = sorted((dt.datetime.fromisoformat(d).replace(tzinfo=dt.timezone.utc).timestamp() * 1000, float(r[quote]))
                        for d, r in (hist.get("rates") or {}).items() if quote in r)
        yesterday = series[-2] if len(series) > 1 else None
        names = FIAT_NAMES.get(code, (code, code))
        stats = []
        if series:
            stats += [{"label": ("Máx. " if es else "High ") + range_label(rng, lang), "value": max(v for _, v in series), "format": "price"},
                      {"label": ("Mín. " if es else "Low ") + range_label(rng, lang), "value": min(v for _, v in series), "format": "price"}]
        stats.append({"label": "Fecha BCE" if es else "ECB date", "value": latest.get("date", ""), "format": "text"})
        return {"market": "forex", "code": code, "quote": quote, "name": names[0] if es else names[1], "pair": f"{code}/{quote}",
                "price": price, "yesterday": yesterday, "series": series, "stats": stats,
                "source": "Banco Central Europeo" if es else "European Central Bank", "updated": latest.get("date"),
                "ranges": ["7d", "1m", "1y"], "range_used": rng}

    async def _fetch(self, spec: dict[str, str], rng: str, lang: str) -> dict[str, Any]:
        if spec["market"] == "crypto":
            return await self._crypto(spec["code"], spec["quote"], rng, lang)
        if spec["market"] == "cuba":
            return await self._cuba(spec["code"], rng, lang)
        return await self._forex(spec["code"], spec["quote"], rng, lang)

    # ------------------------------------------------------------------ public
    async def panel(self, asset: str, quote: str | None = None, rng: str | None = None, compare: str | None = None,
                    focus: str | None = None, market: str | None = None, lang: str = "es", date: str | None = None) -> dict[str, Any]:
        spec = plan(asset, quote, market)
        default = {"crypto": "24h", "cuba": "7d", "forex": "1m"}[spec["market"]]
        rng = rng if rng in RANGES else default
        if focus == "yesterday" and rng == "1h":
            rng = "24h"
        when = _parse_day(date)
        if when:  # a past day: a range that reaches back to it
            ago = (dt.datetime.now(dt.timezone.utc) - when).total_seconds() / 86400
            if ago > 370:
                raise MarketError("I only have about a year of history")
            need = "24h" if ago <= 1 else "7d" if ago <= 6.5 else "1m" if ago <= 29 else "1y"
            if RANGES.index(need) > RANGES.index(rng):
                rng = need
        main = await self._fetch(spec, rng, lang)
        rng = main.get("range_used", rng)
        series = main["series"]
        first = series[0][1] if series else None
        change_pct = main.get("change_24h_pct") if rng == "24h" and main.get("change_24h_pct") is not None else _pct(main["price"], first)
        change_abs = main["price"] - first if first else None
        if rng == "24h" and main.get("yesterday"):
            change_abs = main["price"] - main["yesterday"][1]
            change_pct = main.get("change_24h_pct") if main.get("change_24h_pct") is not None else _pct(main["price"], main["yesterday"][1])
        tr = trend(series, lang)
        panel: dict[str, Any] = {
            "kind": "market", "id": uuid.uuid4().hex[:10], "key": f"{spec['market']}:{spec['code']}/{main['quote']}",
            "market": spec["market"], "code": spec["code"], "quote": main["quote"], "name": main["name"], "pair": main["pair"],
            "symbol": SYMBOLS.get(main["quote"], ""), "price": main["price"], "change_abs": change_abs, "change_pct": change_pct,
            "range": rng, "ranges": main["ranges"], "series": _downsample(series),
            "yesterday": {"t": main["yesterday"][0], "v": main["yesterday"][1]} if main.get("yesterday") else None,
            "stats": main["stats"], "source": main["source"], "source_label": main.get("source_label"),
            "updated": main.get("updated"), "trend": {k: v for k, v in tr.items() if k != "highlights"},
            "highlights": tr["highlights"] if focus == "trend" else [], "focus": focus or "", "lang": lang,
            "query": {"asset": asset, "quote": quote, "compare": compare, "market": market, "date": date},
        }
        if compare:
            try:
                other_spec = plan(compare, quote if spec["market"] != "crypto" else None, None if spec["market"] == "crypto" else market)
                other = await self._fetch(other_spec, rng, lang)
                o_first = other["series"][0][1] if other["series"] else None
                panel["compare"] = {"code": other_spec["code"], "name": other["name"], "pair": other["pair"],
                                    "price": other["price"], "change_pct": _pct(other["price"], o_first),
                                    "series": _downsample(other["series"]),
                                    "same_scale": other["quote"] == main["quote"] and other_spec["market"] == spec["market"],
                                    "yesterday": {"t": other["yesterday"][0], "v": other["yesterday"][1]} if other.get("yesterday") else None}
            except MarketError as exc:
                log.info("market compare %s failed: %s", compare, exc)
        if when and series:
            t = when.timestamp() * 1000 + 12 * 3_600_000  # midday of that day
            near = _closest(series, t)
            if near and abs(near[0] - t) <= 2.5 * 86_400_000:
                day = dt.datetime.fromtimestamp(near[0] / 1000, dt.timezone.utc)
                label = f"{day.day} {_MONTHS_ES[day.month - 1]}" if lang == "es" else day.strftime("%b %-d")
                panel["point"] = {"t": near[0], "v": near[1], "label": label, "date": day.date().isoformat()}
        if spec["market"] == "cuba":
            panel["banks"] = main.get("banks")
        return panel

    @staticmethod
    def summary(panel: dict[str, Any]) -> dict[str, Any]:
        """The facts the assistant says (the screen shows the rest)."""
        def r(v: Any) -> Any:
            if not isinstance(v, (int, float)) or v is None or math.isnan(v):
                return v
            return round(v, 2 if abs(v) >= 1 else 6)

        out: dict[str, Any] = {
            "asset": panel["name"], "pair": panel["pair"], "price": r(panel["price"]), "unit": panel["quote"],
            "range": panel["range"], "change_in_range_pct": r(panel.get("change_pct")), "change_in_range": r(panel.get("change_abs")),
            "source": panel["source"], "updated": panel.get("source_label") or panel.get("updated"),
        }
        if panel.get("yesterday"):
            out["yesterday"] = r(panel["yesterday"]["v"])
        if panel.get("point"):
            p = panel["point"]
            out["on_date"] = {"date": p["date"], "price": r(p["v"]),
                              "change_since_then_pct": r(_pct(panel["price"], p["v"]))}
        elif panel.get("query", {}).get("date"):
            out["on_date"] = "No data point for that day in the history."
        tr = panel.get("trend") or {}
        if tr:
            out["trend"] = {"direction": tr.get("direction"), "high": r(tr.get("high")), "low": r(tr.get("low")),
                            "volatility_pct": tr.get("volatility_pct"), "biggest_rise": r(tr.get("biggest_rise")),
                            "biggest_drop": r(tr.get("biggest_drop"))}
        for s in panel.get("stats") or []:
            out.setdefault("details", {})[s["label"]] = r(s["value"])
        if panel.get("banks"):
            out["official_banks"] = panel["banks"]
        if panel.get("compare"):
            c = panel["compare"]
            out["compared_with"] = {"asset": c["name"], "pair": c["pair"], "price": r(c["price"]),
                                    "change_in_range_pct": r(c.get("change_pct")), "yesterday": r((c.get("yesterday") or {}).get("v"))}
        out["on_screen"] = ("The display shows this as a live chart. Say the key number(s) briefly and naturally, rounding "
                            "sensibly; mention the change and the source only if useful. Numbers in words of the user's language.")
        return out
