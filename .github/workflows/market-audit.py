"""Read the unchanged PR 10 market adapters without credentials or models."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
import json
import math
import os
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import xiaowang_market as market

QUESTIONS = [
    ("fed", "Will the Federal Reserve raise the federal funds target range at its December 2026 FOMC meeting?"),
    ("eggs", "Will at least one additional U.S. state enact a cage-free egg requirement before July 2027?"),
    ("tariffs", "Will a Section 301 overcapacity determination result in new US tariffs or trade measures specifically targeting China before 2027?"),
    ("sec", "Will the SEC adopt a final rule permitting optional semiannual reporting before January 1, 2027?"),
    ("who", "Will the World Health Organization prequalify moxidectin before 2027?"),
    ("support", "Will AI Daily's AI Support among American adults turn negative before 2027?"),
    ("avengers", "Will Avengers: Doomsday set the all-time domestic gross opening weekend record?"),
    ("sudan", "Will South Sudan hold a national presidential election before January 1, 2027?"),
    ("boe", "Will the Bank of England cut its Bank Rate at its December 2026 monetary policy meeting?"),
    ("ecb", "Will the ECB raise its deposit facility rate at its December 2026 monetary policy meeting?"),
]
NAMES = ("polymarket", "manifold", "kalshi")
FETCH = defaultdict(Counter)
RAW = defaultdict(dict)
ORIGINAL = {name: getattr(market, name + "候選") for name in NAMES}
LAST_FETCH = 0.0


def read(url, params, key):
    global LAST_FETCH
    time.sleep(max(0.0, LAST_FETCH + 0.22 - time.monotonic()))
    req = Request(url + ("?" + urlencode(params) if params else ""),
                  headers={"User-Agent": "xiaowang-market-audit/1.0", "Accept": "application/json"})
    try:
        LAST_FETCH = time.monotonic()
        with urlopen(req, timeout=12) as response:
            data = json.load(response)
        FETCH[key]["200/json"] += 1
        return data
    except HTTPError as exc:
        FETCH[key][f"HTTP_{exc.code}"] += 1
    except (URLError, TimeoutError, ValueError) as exc:
        FETCH[key][type(exc).__name__] += 1
    return None


def get(url, params):
    name = next(label for label in NAMES if url == market.接口[label])
    data = read(url, params, name)
    if name == "polymarket" and isinstance(data, dict):
        for event in data.get("events") or []:
            for m in event.get("markets") or []:
                title = m.get("question") or m.get("groupItemTitle") or event.get("title") or ""
                RAW[name][(title, "https://polymarket.com/event/" + (event.get("slug") or ""))] = m
    if name == "manifold" and isinstance(data, list):
        for m in data:
            RAW[name][(m.get("question") or "", m.get("url") or "")] = m
    if name == "kalshi" and isinstance(data, dict):
        for event in data.get("events") or []:
            series = str(event.get("series_ticker") or "").lower()
            ticker = str(event.get("event_ticker") or "").lower()
            for m in event.get("markets") or []:
                title = f"{event.get('title','')} — {m.get('yes_sub_title') or m.get('ticker','')}"
                RAW[name][(title, f"https://kalshi.com/markets/{series}/x/{ticker}")] = m
    return data


def detail(candidate):
    name = candidate.平台
    raw = RAW[name].get((candidate.標題, candidate.網址), {})
    contract_id = raw.get("ticker" if name == "kalshi" else "id")
    row = {"title": candidate.標題, "url": candidate.網址, "value": candidate.價,
           "close_date": candidate.截止, "id": contract_id}
    if name == "polymarket" and raw.get("slug"):
        row["contract_url"] = candidate.網址 + "/" + raw["slug"]
    if not contract_id:
        return dict(row, result="no_contract_id")
    ident = quote(str(contract_id), safe="")
    if name == "polymarket":
        data = read(f"https://gamma-api.polymarket.com/markets/{ident}", {}, name + "_detail")
        if isinstance(data, dict):
            labels = data.get("outcomes")
            labels = json.loads(labels) if isinstance(labels, str) else labels
            prices = data.get("outcomePrices")
            prices = json.loads(prices) if isinstance(prices, str) else prices
            row.update(outcomes=labels, api_prices=prices)
            if (not isinstance(labels, list) or len(labels) != 2
                    or {str(label).lower() for label in labels} != {"yes", "no"}):
                return dict(row, result="not_yes_no")
            value = market._數(prices[[str(label).lower() for label in labels].index("yes")]) if prices else None
        else:
            value = None
    elif name == "manifold":
        data = read(f"https://api.manifold.markets/v0/market/{ident}", {}, name + "_detail")
        value = market._數(data.get("probability")) if isinstance(data, dict) else None
    else:
        data = read(f"https://api.elections.kalshi.com/trade-api/v2/markets/{ident}", {}, name + "_detail")
        m = (data or {}).get("market") or {}
        bid, ask, last = [market._數(m.get(field)) for field in
                          ("yes_bid_dollars", "yes_ask_dollars", "last_price_dollars")]
        row.update(bid=bid, ask=ask, last=last, market_status=m.get("status"))
        value = (bid + ask) / 2 if (bid is not None and ask is not None
                                   and 0 < bid <= ask <= 1 and ask - bid <= 0.20) else None
        if value is None and any(x is not None for x in (bid, ask, last)):
            return dict(row, result="no_tight_two_sided_quote")
    if value is None:
        return dict(row, result="detail_unavailable")
    return dict(row, detail_yes=value, result="within_2pp" if abs(value - candidate.價) <= .02000001 else "different")


def wrapper(name, observed):
    def wrapped(query):
        items = ORIGINAL[name](query)
        observed[name].extend(items)
        return items
    return wrapped


def main():
    if any(os.getenv(k) for k in ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "METACULUS_TOKEN")):
        raise SystemExit("Unexpected credentials present. This probe only reads public data.")
    market._取 = get
    market.檢查法典()
    started = datetime.now(timezone.utc).isoformat()
    rows = []
    for ident, question in QUESTIONS:
        observed = defaultdict(list)
        before = {k: Counter(v) for k, v in FETCH.items()}
        for name in NAMES:
            setattr(market, name + "候選", wrapper(name, observed))
        final = market.撈候選(question)
        details = {}
        cli = {}
        priced = {}
        candidates = {}
        for name in NAMES:
            accepted = [item for item in final if item.平台 == name]
            cli[name] = len(accepted)
            priced[name] = len({c.標題 for c in observed[name] if c.價 is not None})
            candidates[name] = [{"title": c.標題, "url": c.網址, "p": c.價, "close": c.截止}
                                for c in accepted]
            # One displayed candidate from each available source, or three Fed outcomes per source.
            if ident == "fed":
                samples = [c for c in accepted if "dec" in c.標題.lower()][:8]
                samples = samples or accepted[:1]
            else:
                samples = accepted[:1]
            details[name] = [detail(c) for c in samples]
        row = {"id": ident, "question": question, "queries": market.搜尋詞(question),
               "raw_priced_unique": priced, "cli_counts": cli, "candidates": candidates,
               "detail_checks": details,
               "new_http": {k: dict(v - before.get(k, Counter())) for k,v in FETCH.items()
                            if v - before.get(k, Counter())}}
        rows.append(row)
        print("MARKET_ROW " + json.dumps({"id": ident, "cli": cli, "priced": priced,
              "sample_results": {k: dict(Counter(item["result"] for item in checks))
                                 for k, checks in details.items()}},
              ensure_ascii=False), flush=True)
        if ident == "fed":
            print("MARKET_FED " + json.dumps(details, ensure_ascii=False), flush=True)

    out = Path("market-audit-receipt")
    out.mkdir()
    result = {"started": started, "finished": datetime.now(timezone.utc).isoformat(),
              "requests": {k: dict(v) for k, v in FETCH.items()},
              "kalshi_events_cached": len(market._kalshi目錄 or []), "rows": rows,
              "model_calls": 0, "metaculus_posts": 0, "price_definition": "official contract detail within 2 percentage points; Kalshi uses a two-sided midpoint"}
    (out / "audit.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print("MARKET_TOTAL " + json.dumps({k: v for k, v in result.items() if k != "rows"},
                                     ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
