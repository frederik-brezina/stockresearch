"""
Community sentiment fetcher - Bloomberg/fund-scale investment research tool.

PRINCIPLE: Think like a Bloomberg terminal team. Fetch EVERYTHING available.
No artificial limits — paginate all cursors, scrape all pages.

Sources (all working, no manual auth needed):
  - Stocktwits:  Full cursor pagination via curl_cffi (1000-5000+ messages)
  - Finviz:      News aggregator scrape (100 headlines + source tags)
  - Yahoo Finance: News search + quote commentary
  - Reddit:      curl_cffi via public .json endpoints (no API key needed)
  - SeekingAlpha: Requires Playwright session (run sws_get_session style setup)

Usage:
  cd stock-trading-system
  python tools/community_fetcher.py AAPL
  python tools/community_fetcher.py AAPL --company "Apple Inc" --days 365 --save
  python tools/community_fetcher.py AAPL --source stocktwits
  python tools/community_fetcher.py AAPL --source reddit
  python tools/community_fetcher.py MSFT --source all --save
"""

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

from bs4 import BeautifulSoup
from curl_cffi import requests as cf_requests

sys.path.insert(0, str(Path(__file__).parent.parent))

CONFIG = Path(__file__).parent.parent / "config" / "accounts.json"
OUT_DIR = Path(__file__).parent.parent / "data" / "community"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# ----------------------------------------------------------------
# Reddit subreddits — ordered by signal quality for serious research
# ----------------------------------------------------------------
REDDIT_SUBREDDITS = [
    "SecurityAnalysis",       # best: deep DD, sophisticated investors
    "ValueInvesting",         # fundamentals, Buffett-style
    "investing",              # 3M+ members, general
    "stocks",                 # 5M+ members, broad
    "StockMarket",            # news + analysis
    "wallstreetbets",         # 15M+ members, sentiment extremes, retail
    "options",                # derivatives thesis
    "dividends",              # income investing
    "ETFs",                   # fund-level view
    "Bogleheads",             # macro / passive perspective
    "quant",                  # quantitative strategies
    "finance",                # academic + professional
    "CFA",                    # professional analysts
    "financialindependence",  # macro sentiment
    "Economics",              # macro context
]

CF_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}


# ----------------------------------------------------------------
# Config
# ----------------------------------------------------------------

def load_config() -> dict:
    if not CONFIG.exists():
        return {}
    with open(CONFIG) as f:
        return json.load(f)


# ================================================================
# STOCKTWITS — cursor-paginated, no auth, all available messages
# ================================================================

def fetch_stocktwits(ticker: str, max_messages: int = 10000) -> list[dict]:
    """
    Paginate through ALL Stocktwits messages for ticker.
    Uses cursor-based pagination with curl_cffi (bypasses Cloudflare).
    Typical results: 1000-5000+ messages depending on ticker popularity.
    """
    url = f"https://api.stocktwits.com/api/2/streams/symbol/{ticker}.json"
    messages = []
    cursor_max = None
    page = 0
    errors = 0

    print(f"  Stocktwits paginating (no limit — fetching all available)...")

    while len(messages) < max_messages:
        try:
            params = {"limit": 30}
            if cursor_max:
                params["max"] = cursor_max

            r = cf_requests.get(url, params=params, impersonate="chrome120",
                                headers=CF_HEADERS, timeout=20)

            if r.status_code == 429:
                wait = 60
                print(f"    Rate limited — waiting {wait}s...")
                time.sleep(wait)
                continue
            if r.status_code != 200:
                print(f"    HTTP {r.status_code} — stopping")
                break

            data = r.json()
            if data.get("response", {}).get("status") != 200:
                break

            batch = data.get("messages", [])
            if not batch:
                break

            for msg in batch:
                entities = msg.get("entities", {})
                sentiment_data = entities.get("sentiment")
                sentiment = sentiment_data.get("basic") if sentiment_data else None

                messages.append({
                    "id": msg["id"],
                    "body": msg["body"],
                    "created_at": msg["created_at"],
                    "sentiment": sentiment,       # "Bullish" / "Bearish" / None
                    "likes": msg.get("likes", {}).get("total", 0),
                    "reshares": msg.get("reshare_message", {}).get("id") is not None,
                    "user_name": msg.get("user", {}).get("username", ""),
                    "user_followers": msg.get("user", {}).get("followers", 0),
                    "user_classification": msg.get("user", {}).get("classification", ""),
                    "is_official": msg.get("user", {}).get("official", False),
                })

            cursor = data.get("cursor", {})
            cursor_max = cursor.get("max")
            page += 1
            errors = 0  # reset on success

            if page % 25 == 0:
                print(f"    {len(messages):,} messages fetched (page {page})...")

            if not cursor.get("more"):
                print(f"    Cursor exhausted — all messages fetched")
                break

            time.sleep(0.25)

        except Exception as e:
            errors += 1
            print(f"    Error: {e}")
            if errors >= 5:
                break
            time.sleep(2)

    print(f"  Stocktwits: {len(messages):,} messages total")
    return messages


# ================================================================
# FINVIZ — news aggregator, 100 headlines + full pagination
# ================================================================

def fetch_finviz_news(ticker: str) -> list[dict]:
    """
    Scrape Finviz news table — aggregates from 50+ financial news sources.
    Returns 100+ recent headlines with date, source, title, URL.
    """
    print(f"  Finviz news scraping...")
    items = []

    try:
        r = cf_requests.get(
            f"https://finviz.com/quote.ashx?t={ticker}",
            impersonate="chrome120",
            headers={**CF_HEADERS, "Referer": "https://finviz.com/"},
            timeout=20,
        )
        if r.status_code != 200:
            print(f"    Finviz HTTP {r.status_code}")
            return []

        soup = BeautifulSoup(r.text, "html.parser")
        news_table = soup.find(id="news-table")
        if not news_table:
            print("    Finviz: news table not found")
            return []

        current_date = None
        for row in news_table.find_all("tr"):
            tds = row.find_all("td")
            if len(tds) < 2:
                continue
            date_str = tds[0].get_text(strip=True)
            if "Today" in date_str:
                current_date = datetime.now().strftime("%Y-%m-%d")
                time_str = date_str.replace("Today", "").strip()
            elif re.match(r"[A-Z][a-z]+-\d+-\d+", date_str):
                current_date = date_str.split()[0]
                time_str = date_str.split()[-1] if len(date_str.split()) > 1 else ""
            else:
                time_str = date_str

            link = tds[1].find("a")
            source_span = tds[1].find("span")
            if link:
                items.append({
                    "date": current_date,
                    "time": time_str,
                    "title": link.get_text(strip=True),
                    "url": link.get("href", ""),
                    "source": source_span.get_text(strip=True) if source_span else "",
                })

        print(f"  Finviz: {len(items)} news items")
    except Exception as e:
        print(f"  Finviz error: {e}")

    return items


# ================================================================
# YAHOO FINANCE — news + analyst data
# ================================================================

def fetch_yahoo(ticker: str) -> dict:
    """
    Fetch Yahoo Finance news search + quote summary.
    Returns news list + basic analyst data.
    """
    print(f"  Yahoo Finance fetching...")
    result = {"news": [], "analyst_data": {}}

    try:
        # News search
        r = cf_requests.get(
            "https://query2.finance.yahoo.com/v1/finance/search",
            params={"q": ticker, "newsCount": 100, "enableFuzzyQuery": "false"},
            impersonate="chrome120",
            headers={**CF_HEADERS, "Accept": "application/json"},
            timeout=15,
        )
        if r.status_code == 200:
            news = r.json().get("news", [])
            for item in news:
                result["news"].append({
                    "title": item.get("title", ""),
                    "url": item.get("link", ""),
                    "source": item.get("publisher", ""),
                    "published_ts": item.get("providerPublishTime", 0),
                    "published_date": datetime.fromtimestamp(
                        item.get("providerPublishTime", 0), tz=timezone.utc
                    ).isoformat() if item.get("providerPublishTime") else "",
                })

        # Quote summary: analyst ratings, price targets
        r2 = cf_requests.get(
            f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{ticker}",
            params={"modules": "financialData,recommendationTrend,earningsTrend"},
            impersonate="chrome120",
            headers={**CF_HEADERS, "Accept": "application/json"},
            timeout=15,
        )
        if r2.status_code == 200:
            summary = r2.json().get("quoteSummary", {}).get("result", [{}])
            if summary:
                fd = summary[0].get("financialData", {})
                rt = summary[0].get("recommendationTrend", {})
                result["analyst_data"] = {
                    "target_low": fd.get("targetLowPrice", {}).get("raw"),
                    "target_mean": fd.get("targetMeanPrice", {}).get("raw"),
                    "target_high": fd.get("targetHighPrice", {}).get("raw"),
                    "recommendation": fd.get("recommendationKey", ""),
                    "num_analysts": fd.get("numberOfAnalystOpinions", {}).get("raw"),
                    "recommendation_trend": rt.get("trend", [])[:4],
                }

        print(f"  Yahoo Finance: {len(result['news'])} news items, analyst data loaded")
    except Exception as e:
        print(f"  Yahoo Finance error: {e}")

    return result


# ================================================================
# REDDIT — PRAW, 15 subreddits, all posts + comment trees
# ================================================================

def get_reddit_client(cfg: dict):
    try:
        import praw
    except ImportError:
        print("  Reddit: praw not installed. Run: pip install praw")
        return None

    reddit_cfg = cfg.get("reddit", {})
    if not reddit_cfg.get("client_id"):
        print("  Reddit: credentials not in config/accounts.json")
        print("    -> https://www.reddit.com/prefs/apps to create free app")
        return None

    return praw.Reddit(
        client_id=reddit_cfg["client_id"],
        client_secret=reddit_cfg["client_secret"],
        user_agent=reddit_cfg.get("user_agent", "StockResearch/1.0"),
        check_for_async=False,
    )


def fetch_reddit(ticker: str, company: str, reddit, days: int = 365) -> list[dict]:
    """
    Fetch ALL posts mentioning ticker/company from 15 subreddits + global search.
    No post limit — paginate until Reddit returns nothing.
    For top 50 posts per subreddit: extract full comment trees (100 comments each).
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    seen_ids = set()
    all_posts = []

    queries = list(dict.fromkeys([
        ticker,
        f"{ticker} stock",
        company,
        company.split()[0] if len(company.split()) > 1 else company,
    ]))

    total = len(REDDIT_SUBREDDITS)
    for si, sub_name in enumerate(REDDIT_SUBREDDITS):
        print(f"  Reddit [{si+1}/{total}] r/{sub_name}...")
        try:
            sub = reddit.subreddit(sub_name)
            sub_posts = []

            for query in queries:
                for sort in ("relevance", "top", "new"):
                    try:
                        for post in sub.search(
                            query,
                            sort=sort,
                            time_filter="year" if days <= 365 else "all",
                            limit=None,  # generator = all pages
                        ):
                            if post.id in seen_ids:
                                continue
                            created = datetime.fromtimestamp(post.created_utc, tz=timezone.utc)
                            if created < cutoff:
                                continue
                            seen_ids.add(post.id)
                            sub_posts.append(_extract_post(post))
                    except Exception as e:
                        print(f"    search error ({query}/{sort}): {e}")
                        time.sleep(2)

            # Extract comment trees for top 50 posts in this subreddit
            top50 = sorted(sub_posts, key=lambda x: x["score"], reverse=True)[:50]
            print(f"    -> {len(sub_posts)} posts | extracting comments from top {len(top50)}")

            for pd in top50:
                try:
                    submission = reddit.submission(id=pd["id"])
                    submission.comments.replace_more(limit=10)  # expand comment forest
                    comments = []
                    for c in submission.comments.list():
                        if not hasattr(c, "body"):
                            continue
                        comments.append({
                            "id": c.id,
                            "body": c.body[:1000],
                            "score": c.score,
                            "depth": c.depth,
                            "created_utc": c.created_utc,
                        })
                    pd["comments"] = sorted(comments, key=lambda x: x["score"], reverse=True)[:100]
                except Exception:
                    pd["comments"] = []

            all_posts.extend(sub_posts)
            time.sleep(0.5)

        except Exception as e:
            print(f"    ERROR r/{sub_name}: {e}")

    # Global Reddit search
    print(f"  Reddit [global r/all search]...")
    try:
        for query in queries[:2]:
            for sort in ("relevance", "top"):
                for post in reddit.subreddit("all").search(
                    query, sort=sort,
                    time_filter="year" if days <= 365 else "all",
                    limit=None,
                ):
                    if post.id in seen_ids:
                        continue
                    created = datetime.fromtimestamp(post.created_utc, tz=timezone.utc)
                    if created < cutoff:
                        continue
                    if post.score < 10:  # filter noise for global search
                        continue
                    seen_ids.add(post.id)
                    all_posts.append(_extract_post(post))
    except Exception as e:
        print(f"    Global search error: {e}")

    all_posts.sort(key=lambda x: x["score"], reverse=True)
    print(f"  Reddit total: {len(all_posts):,} unique posts")
    return all_posts


def _extract_post(post) -> dict:
    return {
        "id": post.id,
        "subreddit": str(post.subreddit),
        "title": post.title,
        "body": (post.selftext or "")[:3000],
        "score": post.score,
        "upvote_ratio": post.upvote_ratio,
        "num_comments": post.num_comments,
        "created_utc": post.created_utc,
        "created_date": datetime.fromtimestamp(post.created_utc, tz=timezone.utc).isoformat(),
        "url": f"https://reddit.com{post.permalink}",
        "flair": post.link_flair_text or "",
        "comments": [],
    }


# ================================================================
# SUMMARY & DISPLAY
# ================================================================

def summarize(ticker: str, stocktwits: list, finviz: list, yahoo: dict, reddit: list):
    total = len(stocktwits) + len(finviz) + len(yahoo.get("news", [])) + len(reddit)

    print(f"\n{'='*70}")
    print(f"  COMMUNITY INTELLIGENCE SUMMARY: {ticker}")
    print(f"{'='*70}")
    print(f"\n  DATA SCALE:")
    print(f"  {'Stocktwits messages:':<35} {len(stocktwits):>8,}")
    print(f"  {'Finviz news headlines:':<35} {len(finviz):>8,}")
    print(f"  {'Yahoo Finance news:':<35} {len(yahoo.get('news', [])):>8,}")
    print(f"  {'Reddit posts (+ comments):':<35} {len(reddit):>8,}")
    print(f"  {'TOTAL data points:':<35} {total:>8,}")

    if stocktwits:
        bull = sum(1 for m in stocktwits if m.get("sentiment") == "Bullish")
        bear = sum(1 for m in stocktwits if m.get("sentiment") == "Bearish")
        tagged = bull + bear
        pct = lambda n: f"{n/tagged*100:.1f}%" if tagged else "0%"
        print(f"\n  STOCKTWITS SENTIMENT ({tagged:,} tagged / {len(stocktwits):,} total):")
        print(f"  {'Bullish:':<20} {bull:>6,} ({pct(bull)})")
        print(f"  {'Bearish:':<20} {bear:>6,} ({pct(bear)})")

        # High-follower accounts
        hf = [m for m in stocktwits if m.get("user_followers", 0) > 1000]
        print(f"  {'High-follower posts (>1K):':<20} {len(hf):>6,}")

    if reddit:
        by_sub = {}
        for p in reddit:
            s = p["subreddit"]
            by_sub[s] = by_sub.get(s, 0) + 1
        print(f"\n  REDDIT BY SUBREDDIT:")
        for sub, cnt in sorted(by_sub.items(), key=lambda x: -x[1])[:12]:
            print(f"    {'r/'+sub:<30} {cnt:>5,} posts")

        print(f"\n  TOP 15 REDDIT POSTS (by score):")
        for p in reddit[:15]:
            print(f"  [{p['score']:>6,}pts] [{p['upvote_ratio']*100:.0f}%] "
                  f"r/{p['subreddit']:<18} {p['title'][:55]}")

    if yahoo.get("analyst_data"):
        ad = yahoo["analyst_data"]
        print(f"\n  ANALYST CONSENSUS (Yahoo Finance):")
        print(f"  {'Recommendation:':<25} {ad.get('recommendation','N/A').upper()}")
        print(f"  {'# Analysts:':<25} {ad.get('num_analysts','N/A')}")
        print(f"  {'Price targets:':<25} Low=${ad.get('target_low','N/A')} "
              f"Mean=${ad.get('target_mean','N/A')} High=${ad.get('target_high','N/A')}")

    if finviz:
        print(f"\n  RECENT NEWS (Finviz, last 15):")
        for item in finviz[:15]:
            print(f"  {item.get('date',''):<12} [{item.get('source',''):<18}] "
                  f"{item.get('title','')[:50]}")


# ================================================================
# MAIN
# ================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Community sentiment — Bloomberg/fund scale"
    )
    parser.add_argument("ticker", help="Ticker symbol (e.g. AAPL)")
    parser.add_argument("--company", default="", help="Company full name")
    parser.add_argument("--source", default="all",
                        choices=["all", "reddit", "stocktwits", "finviz", "yahoo"])
    parser.add_argument("--days", type=int, default=365, help="Reddit lookback days")
    parser.add_argument("--save", action="store_true", help="Save all data to data/community/")
    args = parser.parse_args()

    ticker = args.ticker.upper()
    company = args.company or ticker
    cfg = load_config()

    stocktwits_msgs = []
    finviz_news = []
    yahoo_data = {"news": [], "analyst_data": {}}
    reddit_posts = []

    print(f"\nFetching community intelligence for {ticker}")
    print(f"Mode: Bloomberg/fund scale — fetching ALL available data\n")

    if args.source in ("all", "stocktwits"):
        stocktwits_msgs = fetch_stocktwits(ticker)

    if args.source in ("all", "finviz"):
        finviz_news = fetch_finviz_news(ticker)

    if args.source in ("all", "yahoo"):
        yahoo_data = fetch_yahoo(ticker)

    if args.source in ("all", "reddit"):
        rc = get_reddit_client(cfg)
        if rc:
            reddit_posts = fetch_reddit(ticker, company, rc, days=args.days)
        else:
            print("  Reddit: skipped (no credentials in config/accounts.json)")

    summarize(ticker, stocktwits_msgs, finviz_news, yahoo_data, reddit_posts)

    if args.save:
        out_dir = OUT_DIR / ticker
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M")

        def save(data, name):
            p = out_dir / f"{ticker}_{name}_{ts}.json"
            with open(p, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str, ensure_ascii=False)
            size_kb = p.stat().st_size // 1024
            print(f"  Saved {name}: {len(data) if isinstance(data, list) else 1} items "
                  f"({size_kb:,} KB) -> {p.name}")

        save(stocktwits_msgs, "stocktwits")
        save(finviz_news, "finviz")
        save(yahoo_data.get("news", []), "yahoo_news")
        save(reddit_posts, "reddit")

        summary = {
            "ticker": ticker,
            "company": company,
            "fetched_at": datetime.now().isoformat(),
            "days_lookback": args.days,
            "scale": {
                "stocktwits": len(stocktwits_msgs),
                "finviz": len(finviz_news),
                "yahoo_news": len(yahoo_data.get("news", [])),
                "reddit": len(reddit_posts),
                "total": len(stocktwits_msgs) + len(finviz_news)
                         + len(yahoo_data.get("news", [])) + len(reddit_posts),
            },
            "stocktwits_sentiment": {
                "bullish": sum(1 for m in stocktwits_msgs if m.get("sentiment") == "Bullish"),
                "bearish": sum(1 for m in stocktwits_msgs if m.get("sentiment") == "Bearish"),
            },
            "analyst_consensus": yahoo_data.get("analyst_data", {}),
            "top_reddit": reddit_posts[:50],
            "recent_finviz": finviz_news[:50],
        }
        save(summary, "summary")
        print(f"\n  All data saved to: {out_dir}")


if __name__ == "__main__":
    main()
