#!/usr/bin/env python3
"""
セクター / 業種情報の取得とキャッシュ（screening.py / new_highs_sector.py 共通）

キャッシュ形式 (results/sector_cache.json):
    {"AAPL": {"sector": "Technology", "industry": "Consumer Electronics"}, ...}
    {"XXXX": {"sector": null, "checked": "2026-11-30"}}   # Yahoo にセクター自体が無い銘柄

取得「失敗」（レート制限・通信エラー）はキャッシュしない。
以前は失敗を "Unknown" として保存していたため、一度失敗した銘柄が永久に Unknown のままになっていた。
"""

import json
import logging
import os
import time
from datetime import date, timedelta

import yfinance as yf

log = logging.getLogger(__name__)

CACHE_FILE      = "results/sector_cache.json"
UNKNOWN         = "Unknown"
NEGATIVE_TTL    = 14     # セクター無しと判明した銘柄を再確認するまでの日数
MAX_FETCH       = 800    # 1 回の実行で新規取得する上限（実行時間の上限を抑える）
REQUEST_SLEEP   = 0.25
FAIL_STREAK_MAX = 5      # 連続失敗がこの回数に達したら待機
COOLDOWN_SEC    = 30
MAX_COOLDOWNS   = 3      # 待機してもダメならこの実行での取得を打ち切る


def load_cache(path: str = CACHE_FILE) -> dict:
    """キャッシュ読み込み。旧形式（値が文字列）も変換し、"Unknown" は再取得対象として捨てる。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning(f"セクターキャッシュを読み込めません ({exc})。空から再構築します")
        return {}

    cache = {}
    for ticker, v in raw.items():
        if isinstance(v, str):
            # 旧形式: 業種(industry)を持たないので、取得枠に余裕があれば取り直す
            if v and v != UNKNOWN:
                cache[ticker] = {"sector": v}
        elif isinstance(v, dict):
            if v.get("sector") or v.get("checked"):
                cache[ticker] = v
    return cache


def save_cache(cache: dict, path: str = CACHE_FILE) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def _needs_fetch(entry: dict | None, today: date) -> int:
    """取得の優先度。0 = 不要, 1 = 業種だけ欠けている, 2 = 未取得/期限切れ"""
    if entry is None:
        return 2
    if entry.get("sector"):
        return 0 if "industry" in entry else 1
    try:
        checked = date.fromisoformat(entry.get("checked", ""))
    except ValueError:
        return 2
    return 2 if today - checked >= timedelta(days=NEGATIVE_TTL) else 0


def fetch_sectors(tickers: list, cache: dict, max_fetch: int = MAX_FETCH) -> dict:
    """
    tickers のセクター/業種を返す: {ticker: (sector, industry)}。
    cache はその場で更新される（呼び出し側で save_cache すること）。
    取得できなかった銘柄は (UNKNOWN, "")。次回の実行で再取得される。
    """
    today = date.today()
    prio = {t: _needs_fetch(cache.get(t), today) for t in tickers}
    to_fetch = sorted((t for t in tickers if prio[t]), key=lambda t: -prio[t])
    skipped = max(0, len(to_fetch) - max_fetch)
    to_fetch = to_fetch[:max_fetch]
    log.info(
        f"セクター取得: 対象 {len(tickers)} 件 / 新規取得 {len(to_fetch)} 件"
        + (f"（上限超過で {skipped} 件は次回へ）" if skipped else "")
    )

    streak = cooldowns = ok = 0
    for i, ticker in enumerate(to_fetch):
        if i and i % 100 == 0:
            log.info(f"  セクター取得進捗: {i}/{len(to_fetch)}（成功 {ok}）")
        try:
            info = yf.Ticker(ticker).info or {}
        except Exception as exc:
            streak += 1
            log.debug(f"  {ticker}: 取得失敗 {exc}")
            if streak >= FAIL_STREAK_MAX:
                cooldowns += 1
                if cooldowns > MAX_COOLDOWNS:
                    log.warning("セクター取得の失敗が続くため、残りは次回の実行に回します")
                    break
                log.warning(f"連続 {streak} 件失敗。{COOLDOWN_SEC} 秒待機します")
                time.sleep(COOLDOWN_SEC)
                streak = 0
            continue

        streak = 0
        sector = info.get("sector")
        if sector:
            cache[ticker] = {"sector": sector, "industry": info.get("industry") or ""}
            ok += 1
        elif cache.get(ticker, {}).get("sector"):
            pass  # 旧キャッシュのセクターは残す（業種だけ取れなかった）
        elif info.get("quoteType") or info.get("symbol"):
            # 応答はあるがセクター情報が無い（SPAC・新規上場など）→ しばらく再確認しない
            cache[ticker] = {"sector": None, "checked": today.isoformat()}
        time.sleep(REQUEST_SLEEP)

    log.info(f"セクター取得完了: 成功 {ok}/{len(to_fetch)}")

    out = {}
    for t in tickers:
        e = cache.get(t) or {}
        out[t] = (e.get("sector") or UNKNOWN, e.get("industry") or "")
    return out


if __name__ == "__main__":
    # キャッシュの未取得分・業種欠けを埋める（手動バックフィル用）
    #   python sector_data.py
    # 対象 = キャッシュ内の銘柄 + 過去の結果 CSV に登場した銘柄
    import glob

    import pandas as pd

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")
    c = load_cache()
    seen = dict.fromkeys(c)
    for f in sorted(glob.glob("results/new_highs_stocks*.csv") + glob.glob("results/screening_*.csv")
                    + ["results/latest.csv"]):
        try:
            seen.update(dict.fromkeys(pd.read_csv(f, usecols=["Ticker"])["Ticker"].astype(str)))
        except (OSError, ValueError):
            continue
    all_tickers = list(seen)
    fetch_sectors(all_tickers, c, max_fetch=len(all_tickers))
    save_cache(c)
    filled = sum(1 for v in c.values() if v.get("sector"))
    log.info(f"保存しました: セクター判明 {filled}/{len(all_tickers)}")
