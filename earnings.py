#!/usr/bin/env python3
"""
次の決算発表日の取得とキャッシュ（トレンドテンプレート通過銘柄に「決算まで◯日」を出すため）

決算をまたいで新規に買うと、決算の結果しだいで大きく窓を開けて下げることがある。
ミネルヴィニ流では決算の直前（2 週間以内）の新規買いは避けるので、その判断に使う。

キャッシュ形式 (results/earnings_cache.json):
    {"PANW": {"date": "2027-02-17", "fetched": "2026-12-03"},
     "XXXX": {"date": null, "fetched": "2026-12-03"}}     # 予定日が出ていない銘柄

取り直す条件
  - 未取得
  - 取得から REFRESH_DAYS 日以上たった（予定日は変わることがある）
  - 決算日を過ぎた（次の予定日に更新する。発表されるまでは毎日は取りに行かない: PAST_RETRY_DAYS）
取得の失敗（通信エラー・レート制限）はキャッシュしない。
"""

import json
import logging
import os
import time
from datetime import date, timedelta

import yfinance as yf

log = logging.getLogger(__name__)

CACHE_FILE      = "results/earnings_cache.json"
REFRESH_DAYS    = 7      # 予定日の取り直し間隔
PAST_RETRY_DAYS = 2      # 決算日を過ぎた銘柄・予定日が無い銘柄を取り直す間隔
MAX_FETCH       = 600    # 1 回の実行で取得する上限（実行時間を抑える）
REQUEST_SLEEP   = 0.2
FAIL_STREAK_MAX = 5
COOLDOWN_SEC    = 30
MAX_COOLDOWNS   = 3


def load_cache(path: str = CACHE_FILE) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning(f"決算日キャッシュを読み込めません ({exc})。空から作り直します")
        return {}
    return {t: v for t, v in raw.items() if isinstance(v, dict) and v.get("fetched")}


def save_cache(cache: dict, path: str = CACHE_FILE) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def _d(s) -> date | None:
    try:
        return date.fromisoformat(s) if s else None
    except (TypeError, ValueError):
        return None


def needs_fetch(entry: dict | None, today: date) -> bool:
    if not entry:
        return True
    fetched = _d(entry.get("fetched"))
    if fetched is None:
        return True
    age = (today - fetched).days
    d = _d(entry.get("date"))
    if d is None or d < today:
        return age >= PAST_RETRY_DAYS
    return age >= REFRESH_DAYS


def _next_date(cal, today: date) -> date | None:
    """yfinance の calendar から、今日以降でいちばん近い決算日（予定日が幅で出るときは早い方）"""
    if not isinstance(cal, dict):
        return None
    ds = cal.get("Earnings Date") or []
    ds = [d for d in ds if isinstance(d, date)]
    up = sorted(d for d in ds if d >= today)
    return up[0] if up else (max(ds) if ds else None)


def fetch_earnings(tickers: list, cache: dict, max_fetch: int = MAX_FETCH, today: date | None = None) -> dict:
    """tickers の次の決算日 {ticker: "YYYY-MM-DD" or None}。cache はその場で更新される"""
    today = today or date.today()
    to_fetch = [t for t in dict.fromkeys(tickers) if needs_fetch(cache.get(t), today)]
    skipped = max(0, len(to_fetch) - max_fetch)
    to_fetch = to_fetch[:max_fetch]
    log.info(f"決算日の取得: 対象 {len(tickers)} 件 / 取得 {len(to_fetch)} 件"
             + (f"（上限超過で {skipped} 件は次回へ）" if skipped else ""))

    streak = cooldowns = ok = 0
    for ticker in to_fetch:
        try:
            cal = yf.Ticker(ticker).calendar
        except Exception as exc:
            streak += 1
            log.debug(f"  {ticker}: 決算日の取得失敗 {exc}")
            if streak >= FAIL_STREAK_MAX:
                cooldowns += 1
                if cooldowns > MAX_COOLDOWNS:
                    log.warning("決算日の取得の失敗が続くため、残りは次回の実行に回します")
                    break
                log.warning(f"連続 {streak} 件失敗。{COOLDOWN_SEC} 秒待機します")
                time.sleep(COOLDOWN_SEC)
                streak = 0
            continue
        streak = 0
        d = _next_date(cal, today)
        cache[ticker] = {"date": d.isoformat() if d else None, "fetched": today.isoformat()}
        ok += 1
        time.sleep(REQUEST_SLEEP)
    log.info(f"決算日の取得完了: 成功 {ok}/{len(to_fetch)}")

    return {t: (cache.get(t) or {}).get("date") for t in tickers}


def upcoming(cache: dict, today: date | None = None) -> dict:
    """キャッシュにある全銘柄の、今日以降の決算日 {ticker: "YYYY-MM-DD"}（保有銘柄の表示用）"""
    today = today or date.today()
    out = {}
    for t, e in cache.items():
        d = _d(e.get("date"))
        if d is not None and d >= today:
            out[t] = d.isoformat()
    return out
