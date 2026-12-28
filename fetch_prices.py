"""Fetch closing prices from Yahoo Finance and write prices.json.
Run by the GitHub Action. Holds tickers and prices only - no amounts.
For each symbol: latest close, previous close, and closes 1 week, 1 month,
1 year ago and at the last year end (for week / month / year moves)."""
import json, time, datetime, urllib.request
from zoneinfo import ZoneInfo

TICKERS = ["CSPX.L", "CUKX.L", "III.L", "RCP.L", "SHEL.L", "SIE.DE", "SKWD", "SMT.L",
           "VALL.L", "VAPX.L", "VBK", "VERX.L", "VHT", "VJPB.L", "VUAG.L", "VUKE.L",
           "VUSA.L", "VV", "XDEW.L", "XDEX.L", "XMJP.L", "VWRL.L"]
FX = ["GBPUSD=X", "EURGBP=X"]
D = datetime.date
BASE_DATE = D(2026, 10, 29)  # holdings file baseline ("Since 29 Oct")


def back(day, months=0, days=0, years=0):
    if days:
        return day - datetime.timedelta(days=days)
    y, m = day.year - years, day.month - months
    while m < 1:
        m += 12; y -= 1
    for dd in (day.day, 30, 29, 28):
        try:
            return D(y, m, dd)
        except ValueError:
            pass


def close_on_or_before(rows, target):
    best = None
    for d, c in rows:
        if d <= target:
            best = c
        else:
            break
    return best


def fetch(sym):
    """(meta, sorted [(date, close)], splits [(date, ratio)], dividends [(ex-date, amount)]),
    dates in the exchange's own time zone."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=13mo&interval=1d&events=div%2Csplit"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    r = json.load(urllib.request.urlopen(req, timeout=25))["chart"]["result"][0]
    tz = ZoneInfo(r["meta"].get("exchangeTimezoneName") or "UTC")
    day = lambda t: datetime.datetime.fromtimestamp(t, tz).date()
    byday = {}
    for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]):
        if c is not None:  # keep the last bar for each date (Yahoo sometimes repeats today)
            byday[day(t)] = c
    splits = sorted((day(e["date"]), e["numerator"] / e["denominator"])
                    for e in r.get("events", {}).get("splits", {}).values())
    divs = sorted((day(e["date"]), e["amount"]) for e in r.get("events", {}).get("dividends", {}).values())
    return r["meta"], sorted(byday.items()), splits, divs


def reinvested(rows, divs, target):
    """Close on or before target, scaled down for dividends since, so that today's price over it is
    a total return. Built from the dividends themselves: Yahoo's adjusted close leaves out the
    dividends on London shares quoted in pence (Shell, 3i, RIT, Scottish Mortgage)."""
    start = [d for d, _ in rows if d <= target]
    if not start:
        return None
    price = close_on_or_before(rows, target)
    for ex, amount in divs:
        before = [c for d, c in rows if d < ex]
        if start[-1] < ex <= rows[-1][0] and before:
            price *= 1 - amount / before[-1]
    return price


def holiday(raw):
    """Newest London date if hardly any London line has it: the exchange is shut and the few
    bars are off-exchange trades, not closes. None on a normal day."""
    last = [rows[-1][0] for s, (_, rows, *_) in raw.items() if s.endswith(".L")]
    if not last or last.count(max(last)) * 3 >= len(last):
        return None
    return max(last)


def summarise(meta, rows, splits, divs, drop=None):
    dropped = drop is not None and rows[-1][0] == drop and len(rows) > 1
    if dropped:
        rows = rows[:-1]
    last_d, last_c = rows[-1]
    live = None if dropped else meta.get("regularMarketPrice")
    if live and 0.4 < live / last_c < 2.5:  # beyond that it is a pence/pounds glitch, not a move
        last_c = live
    prev = rows[-2][1] if len(rows) > 1 else None
    rnd = lambda v: None if v is None else round(v, 6)
    out = {"cur": meta.get("currency"), "date": last_d.isoformat(),
            "close": rnd(last_c), "prev": rnd(prev),
            "w": rnd(close_on_or_before(rows, back(last_d, days=7))),
            "m": rnd(close_on_or_before(rows, back(last_d, months=1))),
            "y": rnd(close_on_or_before(rows, back(last_d, years=1))),
            "ytd": rnd(close_on_or_before(rows, D(last_d.year - 1, 12, 31))),
            "base": rnd(close_on_or_before(rows, BASE_DATE))}
    ytd = D(last_d.year - 1, 12, 31)
    out["tr"] = {k: rnd(reinvested(rows, divs, t)) for k, t in (
        ("prev", rows[-2][0] if len(rows) > 1 else last_d), ("w", back(last_d, days=7)),
        ("m", back(last_d, months=1)), ("y", back(last_d, years=1)), ("ytd", ytd))}
    paid = [[d.isoformat(), a] for d, a in divs if d <= last_d]
    if paid:
        out["divs"] = paid  # the app adds those since the holdings baseline to "Since"
    recent = [[d.isoformat(), k] for d, k in splits if d > BASE_DATE]
    if recent:
        out["splits"] = recent  # the app multiplies units held before these dates
    return out


def main():
    out = {"updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
           "prices": {}, "fx": {}, "errors": [], "failed": []}
    raw = {}
    for s in TICKERS + FX:
        try:
            raw[s] = fetch(s)
            raw[s][1][-1]  # no closes at all counts as a failure
        except Exception as e:  # keep going; old prices are kept below
            out["errors"].append(f"{s}: {e}")
            raw.pop(s, None)
            out["failed"].append(s)  # app flags these: price carried over from an earlier run
        time.sleep(0.4)
    shut = holiday(raw)
    for s, (meta, rows, splits, divs) in raw.items():
        (out["fx"] if s in FX else out["prices"])[s] = summarise(
            meta, rows, splits, divs, shut if s.endswith(".L") else None)
    try:
        old = json.load(open("prices.json"))
        for k in ("prices", "fx"):
            for s, v in old.get(k, {}).items():
                out[k].setdefault(s, v)
    except FileNotFoundError:
        pass
    json.dump(out, open("prices.json", "w"), indent=1)
    print(f"{len(out['prices'])} prices, {len(out['errors'])} errors")


if __name__ == "__main__":
    main()
