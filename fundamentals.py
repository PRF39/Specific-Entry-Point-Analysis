#!/usr/bin/env python3
"""
業績（EPS・売上の伸び）の取得・キャッシュと、ミネルヴィニ流の目安による判定

ミネルヴィニは、チャートが良いだけでなく業績が伸びている（できれば加速している）銘柄を選ぶ。
  ◎ (A)  EPS の前年同期比 +25% 以上で、前の期より加速している（または黒字化）、かつ売上 +15% 以上
  ○ (B)  上のどちらか一方を満たす（黒字化は 2 期続けて、または前の期が +25% 以上のときだけ EPS の条件を満たすとする）
  △ (C)  どちらも満たさない（EPS は前年割れではない）
  ✕ (D)  EPS（黒字の銘柄）または売上が前年割れ、または赤字が拡大
EPS は Yahoo の決算ごとの調整後 EPS（Reported EPS）。前年同期の EPS が 0 以下のときは率を出さず、
黒字化（"turn"）・赤字（"loss"）・赤字拡大（"lossw"）として扱う。

キャッシュ形式 (results/fundamentals_cache.json):
    {"NET": {"fetched": "2026-12-04", "last": "2026-11-05", "next": "2027-02-09",
             "eps": [40.7, 38.1, 56.3], "rev": [39.2], "eps_est": 54.3, "rev_est": 37.8}}
      eps / rev  直近の期から古い順の前年同期比（%）。eps は "turn" / "loss" / "lossw" のこともある
      eps_est / rev_est  次の決算（まだ発表されていない期）のアナリスト予想の前年同期比（%）

取り直す条件
  - 未取得、または取得から REFRESH_DAYS 日以上たった（予想は少しずつ変わる）
  - 次の決算日（next）を過ぎた。発表後もデータが更新されていなければ PAST_RETRY_DAYS 日ごとに取り直す
取得の失敗（通信エラー・レート制限）はキャッシュしない。
"""

import json
import logging
import math
import os
import time
from datetime import date

import pandas as pd
import yfinance as yf

log = logging.getLogger(__name__)

CACHE_FILE      = "results/fundamentals_cache.json"
REFRESH_DAYS    = 14
PAST_RETRY_DAYS = 2
MAX_FETCH       = 500    # 1 回の実行で取得する上限（初回は約 340 銘柄 × 2 秒）
REQUEST_SLEEP   = 0.2
FAIL_STREAK_MAX = 5
COOLDOWN_SEC    = 30
MAX_COOLDOWNS   = 3
N_QUARTERS      = 3      # EPS の前年同期比を出す期の数（直近から）

# 判定の基準（ミネルヴィニの目安）
EPS_MIN = 25.0
REV_MIN = 15.0
GRADES = {"A": "◎", "B": "○", "C": "△", "D": "✕"}
GRADE_SCORE = {"A": 3, "B": 2, "C": 1, "D": 0}


def load_cache(path: str = CACHE_FILE) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning(f"業績キャッシュを読み込めません ({exc})。空から作り直します")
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
    if age >= REFRESH_DAYS:
        return True
    nxt = _d(entry.get("next"))
    if nxt is not None and nxt < today:
        # 決算の後に 1 回は取り直す。それでも更新されていなければ数日おき
        return fetched <= nxt or age >= PAST_RETRY_DAYS
    return False


# ── 前年同期比 ─────────────────────────────────────────────

def _ok(x) -> bool:
    return isinstance(x, (int, float)) and not (isinstance(x, float) and math.isnan(x))


def yoy(cur: float, prev: float):
    """前年同期比（%）。前年が 0 以下なら "turn"（黒字化）/ "loss"（赤字のまま・縮小）/ "lossw"（赤字拡大）"""
    if prev > 0:
        return round((cur / prev - 1) * 100, 1)
    if cur > 0:
        return "turn"
    return "lossw" if cur < prev else "loss"


def quarterly_yoy(points: list[tuple[date, float]], n: int = N_QUARTERS) -> list:
    """[(決算日, 値)] → 直近から n 期分の前年同期比。前年同期 = 330〜400 日前の決算"""
    pts = sorted(((d, v) for d, v in points if d is not None and _ok(v)), reverse=True)
    out = []
    for i, (d, v) in enumerate(pts[:n]):
        prev = next((pv for pd_, pv in pts[i + 1:] if 330 <= (d - pd_).days <= 400), None)
        if prev is None:
            break
        if v <= 0 and prev > 0:
            out.append(round((v / prev - 1) * 100, 1))   # 黒字 → 赤字（大きな前年割れ）
        else:
            out.append(yoy(v, prev))
    return out


def _growth(df, row: str = "0q"):
    try:
        g = df.loc[row, "growth"]
    except (AttributeError, KeyError, TypeError):
        return None
    return round(float(g) * 100, 1) if _ok(g) else None


def fetch_one(ticker: str, today: date) -> dict:
    """1 銘柄の業績。通信エラーは例外のまま（キャッシュしない）"""
    tk = yf.Ticker(ticker)
    ed = tk.get_earnings_dates(limit=16)
    eps_pts, nxt, last = [], None, None
    if isinstance(ed, pd.DataFrame) and not ed.empty and "Reported EPS" in ed.columns:
        for ts, rep in ed["Reported EPS"].items():
            d = ts.date()
            if _ok(rep):
                eps_pts.append((d, float(rep)))
                last = max(last, d) if last else d
            elif d >= today and (nxt is None or d < nxt):
                nxt = d
    rev_pts = []
    qi = tk.quarterly_income_stmt
    if isinstance(qi, pd.DataFrame) and "Total Revenue" in qi.index:
        rev_pts = [(c.date(), float(v)) for c, v in qi.loc["Total Revenue"].items() if _ok(v) and v > 0]
    rev = [g for g in quarterly_yoy(rev_pts, 2) if _ok(g)]
    return {
        "fetched": today.isoformat(),
        "last":    last.isoformat() if last else None,
        "next":    nxt.isoformat() if nxt else None,
        "eps":     quarterly_yoy(eps_pts),
        "rev":     rev,
        "eps_est": _growth(tk.earnings_estimate),
        "rev_est": _growth(tk.revenue_estimate),
    }


def fetch(tickers: list, cache: dict, max_fetch: int = MAX_FETCH, today: date | None = None) -> dict:
    """tickers の業績 {ticker: キャッシュの値 or None}。cache はその場で更新される"""
    today = today or date.today()
    to_fetch = [t for t in dict.fromkeys(tickers) if needs_fetch(cache.get(t), today)]
    skipped = max(0, len(to_fetch) - max_fetch)
    to_fetch = to_fetch[:max_fetch]
    log.info(f"業績の取得: 対象 {len(tickers)} 件 / 取得 {len(to_fetch)} 件"
             + (f"（上限超過で {skipped} 件は次回へ）" if skipped else ""))

    streak = cooldowns = ok = 0
    for ticker in to_fetch:
        try:
            cache[ticker] = fetch_one(ticker, today)
        except Exception as exc:
            streak += 1
            log.debug(f"  {ticker}: 業績の取得失敗 {exc}")
            if streak >= FAIL_STREAK_MAX:
                cooldowns += 1
                if cooldowns > MAX_COOLDOWNS:
                    log.warning("業績の取得の失敗が続くため、残りは次回の実行に回します")
                    break
                log.warning(f"連続 {streak} 件失敗。{COOLDOWN_SEC} 秒待機します")
                time.sleep(COOLDOWN_SEC)
                streak = 0
            continue
        streak = 0
        ok += 1
        time.sleep(REQUEST_SLEEP)
    log.info(f"業績の取得完了: 成功 {ok}/{len(to_fetch)}")
    return {t: cache.get(t) for t in tickers}


# ── 判定 ───────────────────────────────────────────────────

def grade(e: dict | None) -> str | None:
    """業績の判定 "A"(◎) / "B"(○) / "C"(△) / "D"(✕)。データが無ければ None"""
    if not e:
        return None
    eps, rev = e.get("eps") or [], e.get("rev") or []
    if not eps and not rev:
        return None
    e0 = eps[0] if eps else None
    e1 = eps[1] if len(eps) > 1 else None
    r0 = rev[0] if rev else None
    if (_ok(e0) and e0 < 0) or e0 == "lossw" or (_ok(r0) and r0 < 0):
        return "D"
    # 加速 = 前の期より伸び率が大きい（前の期が黒字化・赤字なら、今期の +25% 以上は改善とみなす）。
    # 黒字化は 1 回だけ（治験の一時金などで一度だけ黒字になったバイオなど）では数えず、前の期も伸びていること
    if e0 == "turn":
        eps_ok = e1 == "turn" or (_ok(e1) and e1 >= EPS_MIN)
    else:
        eps_ok = _ok(e0) and e0 >= EPS_MIN and (not _ok(e1) or e0 > e1)
    rev_ok = _ok(r0) and r0 >= REV_MIN
    if eps_ok and rev_ok:
        return "A"
    if eps_ok or rev_ok:
        return "B"
    return "C"


FUND_COLUMNS = ["Fund_Grade", "EPS_Growth", "EPS_Growth_Prev", "EPS_Growth_Prev2",
                "Revenue_Growth", "EPS_Est_Growth", "Revenue_Est_Growth"]


def columns(e: dict | None) -> dict:
    """CSV の列（EPS の伸び率は数値か "turn" / "loss" / "lossw"）"""
    if not e:
        return {c: None for c in FUND_COLUMNS}
    eps = list(e.get("eps") or []) + [None] * 3
    rev = e.get("rev") or []
    return {
        "Fund_Grade":         grade(e),
        "EPS_Growth":         eps[0],
        "EPS_Growth_Prev":    eps[1],
        "EPS_Growth_Prev2":   eps[2],
        "Revenue_Growth":     rev[0] if rev else None,
        "EPS_Est_Growth":     e.get("eps_est"),
        "Revenue_Est_Growth": e.get("rev_est"),
    }
