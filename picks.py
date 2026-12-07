#!/usr/bin/env python3
"""
今日の注目（買い候補の自動採点、100 点満点）

手作業で見ていた「強い業種の、いちばん強い銘柄が、買い場の近くにいて、業績も伸びている」を点数にする。
  買い場  30 点  VCP のブレイク・ブレイク待ち、または 3 か月高値（直前 3 日を除く）の近くで値動きが締まっている
  RS      15 点  RS ランク 95 以上 15 / 90 以上 10 / 85 以上 5
  RS 線   10 点  先行（株価より先に新高値）10 / 新高値 5
  業種    15 点  新高値の業種ランキング 10 位以内 15 / 20 位以内 8
  業績    30 点  ◎ 30 / ○ 15（fundamentals.grade）
対象外: 買い場から遠い・+5% を超えて伸びている・ブレイク失敗・決算まで 14 日以内・業績 ✕
"""

import glob
import os
from datetime import date

import pandas as pd

TOP_N        = 5
EARN_DAYS    = 14     # 決算までこの日数以内は対象外（決算をまたいで新規に買わない）
CHASE_MAX    = 5.0    # ピボット（3 か月高値）から +5% を超えたら追いかけない
STOP_PCT     = 7.5    # 損切りの目安（買う価格から −%）
PICK_MIN     = 55     # これ未満は「目安未満」（10 年の検証で 55 点未満は候補全体と同じ程度の成績: PF 1.11〜1.12、55 点以上は 1.27）

# 3 か月高値（ピボットの代わり）: 直前 3 日を除いた直近 63 営業日の最高値
HIGH_DAYS    = 63
HIGH_SKIP    = 3
RANGE_DAYS   = 10

SETUP_COLUMNS = ["High_3M", "High_3M_Pct", "Range_10D_Pct", "Volume_Pct"]


def setup_columns(close: pd.Series, high: pd.Series | None, low: pd.Series | None,
                  volume: pd.Series | None) -> dict:
    """3 か月高値・そこからの位置・直近 10 日の値幅・今日の出来高（50 日平均比）"""
    empty = {c: None for c in SETUP_COLUMNS}
    if close is None or len(close) < HIGH_DAYS + 1:
        return empty
    h = close if high is None else high.reindex(close.index).fillna(close)
    l = close if low is None else low.reindex(close.index).fillna(close)
    last = float(close.iloc[-1])
    hi3 = float(h.iloc[-HIGH_DAYS:-HIGH_SKIP].max())
    rng = (float(h.iloc[-RANGE_DAYS:].max()) - float(l.iloc[-RANGE_DAYS:].min())) / last * 100
    vp = None
    if volume is not None:
        v = volume.reindex(close.index).fillna(0)
        avg = float(v.iloc[-51:-1].mean())
        vp = round(float(v.iloc[-1]) / avg * 100) if avg > 0 else None
    return {"High_3M": round(hi3, 2), "High_3M_Pct": round((last / hi3 - 1) * 100, 1),
            "Range_10D_Pct": round(rng, 1), "Volume_Pct": vp}


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


def _setup(r) -> tuple[int, str, float | None]:
    """買い場の点数・説明・買う価格の目安（ピボット）"""
    st = r.get("VCP_Status")
    pp, pv = _f(r.get("Pivot_Pct")), _f(r.get("Pivot"))
    best = (0, "", None)
    if st in ("breakout", "recent_breakout") and pp is not None and 0 <= pp <= CHASE_MAX:
        best = (30, "ブレイク（VCP）", pv)
    elif st == "near_pivot":
        best = (25, "ブレイク待ち（VCP）", pv)
    elif st == "breakout_low_volume" and pp is not None and 0 <= pp <= CHASE_MAX:
        best = (15, "ブレイク（出来高不足）", pv)
    elif st == "forming":
        best = (10, "VCP形成中", pv)
    h3, rg, vp, hi = (_f(r.get(k)) for k in ("High_3M_Pct", "Range_10D_Pct", "Volume_Pct", "High_3M"))
    if h3 is None:
        return best
    if 0 <= h3 <= CHASE_MAX:
        alt = (20, "3か月高値を出来高を伴って上抜け", hi) if vp is not None and vp >= 100 \
            else (12, "3か月高値を上抜け（出来高は平均以下）", hi)
    elif -5 <= h3 < 0 and rg is not None and rg <= 8:
        alt = (20, "高値の手前で値動きが締まっている", hi)
    elif -5 <= h3 < 0 and rg is not None and rg <= 12:
        alt = (12, "高値の手前", hi)
    elif -10 <= h3 < -5 and rg is not None and rg <= 10:
        alt = (8, "ベースの中（高値まで5〜10%）", hi)
    else:
        alt = (0, "", None)
    return best if best[0] >= alt[0] else alt


def score(r, today: date) -> dict | None:
    """1 銘柄の採点 {"score", "why": [理由], "pivot", "price", "entry", "limit", "stop"}。対象外なら None"""
    if r.get("VCP_Status") in ("failed_breakout", "extended"):
        return None
    h3 = _f(r.get("High_3M_Pct"))
    if h3 is not None and h3 > CHASE_MAX and r.get("VCP_Status") not in ("near_pivot", "forming"):
        return None
    ed = r.get("Earnings_Date")
    if isinstance(ed, str) and ed:
        try:
            days = (date.fromisoformat(ed) - today).days
        except ValueError:
            days = None
        if days is not None and 0 <= days <= EARN_DAYS:
            return None
    fg = r.get("Fund_Grade")
    if fg == "D":
        return None
    pts, why, entry = _setup(r)
    if pts == 0:
        return None
    why = [why]
    rs = _f(r.get("RS_Rank")) or 0
    if rs >= 95:
        pts += 15
    elif rs >= 90:
        pts += 10
    elif rs >= 85:
        pts += 5
    why.append(f"RS {rs:.0f}")
    if str(r.get("RS_Line_Lead")).lower() == "true":
        pts += 10
        why.append("RS線 先行")
    elif str(r.get("RS_Line_New_High")).lower() == "true":
        pts += 5
        why.append("RS線 新高値")
    ir = _f(r.get("Industry_Rank"))
    if ir is not None and ir <= 10:
        pts += 15
    elif ir is not None and ir <= 20:
        pts += 8
    if ir is not None:
        why.append(f"業種#{int(ir)}")
    if fg == "A":
        pts += 30
        why.append("業績◎")
    elif fg == "B":
        pts += 15
        why.append("業績○")
    elif fg == "C":
        why.append("業績△")
    # 買う価格: ピボットの下ならピボット、上抜け済みなら今の株価（ピボット +5% までが買える範囲）
    price = _f(r.get("Price"))
    pivot = entry if entry else _f(r.get("High_3M"))
    entry = max(pivot or 0, price or 0) or None
    return {"score": pts, "why": why, "pivot": pivot, "price": price, "entry": entry,
            "limit": round(pivot * (1 + CHASE_MAX / 100), 2) if pivot else None,
            "stop": round(entry * (1 - STOP_PCT / 100), 2) if entry else None}


def top(rows: list[dict], today: date, n: int = TOP_N) -> list[dict]:
    """採点の高い順に n 銘柄（score の返り値 + "t", "rs"）。同点は RS の高い順"""
    out = []
    for r in rows:
        s = score(r, today)
        if s:
            out.append(dict(s, t=str(r["Ticker"]), rs=_f(r.get("RS_Rank")) or 0))
    out.sort(key=lambda x: (-x["score"], -x["rs"]))
    return out[:n]


# ── 今日の注目の答え合わせ（実際に出した上位の、その後）─────────────────────
# 過去の screening_YYYYMMDD.csv の Pick_Score（その日の採点）から、その日の上位を選び直し、
# 10 年の検証（backtest_picks.py）と同じ買い方・売り方で、その後の株価に当てはめる:
#   ピボットを上抜けたら買う（10 営業日待つ。+5% を超えたら買わない）→ −7.5% で損切り、+20% で利確、どちらも無ければ 60 営業日後
TRACK_FILES = 90      # 何日分の結果をさかのぼるか
WAIT_DAYS   = 10
HOLD_DAYS   = 60
TARGET_PCT  = 20.0
REPICK_DAYS = 20      # 同じ銘柄は 20 営業日のあいだ数え直さない（検証と同じ）


def live_trade(c, h, l, i: int, pivot: float) -> dict:
    """i 日目（選んだ日）からの売買。state: wait（上抜け待ち）/ skip（買えず）/ open（保有中）/ stop / target / time"""
    n = len(c)
    lim = pivot * (1 + CHASE_MAX / 100)
    j, px = None, None
    if c[i] >= pivot:
        if c[i] > lim:
            return {"state": "skip"}
        j, px = i, float(c[i])
    else:
        for k in range(i + 1, min(i + WAIT_DAYS, n - 1) + 1):
            if h[k] > pivot:
                px = max(pivot, float(l[k]))
                if px > lim:
                    return {"state": "skip"}
                j = k
                break
        if j is None:
            return {"state": "wait" if n - 1 < i + WAIT_DAYS else "skip"}
    stop, target = px * (1 - STOP_PCT / 100), px * (1 + TARGET_PCT / 100)
    for k in range(j + 1, min(j + HOLD_DAYS, n - 1) + 1):
        if l[k] <= stop:
            return {"state": "stop", "result": -STOP_PCT, "entry": px}
        if h[k] >= target:
            return {"state": "target", "result": TARGET_PCT, "entry": px}
    if n - 1 >= j + HOLD_DAYS:
        return {"state": "time", "result": round(float(c[j + HOLD_DAYS] / px - 1) * 100, 2), "entry": px}
    return {"state": "open", "result": round(float(c[-1] / px - 1) * 100, 2), "entry": px}


def _arrays(t, close: dict, high: dict, low: dict):
    c = close.get(t)
    if c is None or len(c) < 2:
        return None
    c = c.dropna()
    h = (high.get(t) if high.get(t) is not None else c).reindex(c.index).fillna(c)
    lw = (low.get(t) if low.get(t) is not None else c).reindex(c.index).fillna(c)
    return c.index, c.to_numpy("float64"), h.to_numpy("float64"), lw.to_numpy("float64")


def track(close: dict, high: dict, low: dict, before: str, results_dir: str = "results",
          files: int = TRACK_FILES, n: int = TOP_N) -> dict:
    """before（YYYYMMDD、今日）より前の結果の答え合わせ。
    返り値 {"days": [{"date", "picks": [{"t", "score", "pivot", "state", "result"}]}]（新しい順）,
            "groups": {"top": [結果…], "hi": [55 点以上], "all": [採点された候補すべて]}}"""
    paths = sorted(glob.glob(os.path.join(results_dir, "screening_[0-9]*.csv")))
    paths = [p for p in paths if os.path.basename(p)[10:18].isdigit() and os.path.basename(p)[10:18] < before]
    paths = paths[-files:]
    cache: dict = {}
    last: dict = {"top": {}, "hi": {}, "all": {}}    # 銘柄 → 最後に数えた結果ファイルの番号（選び直しを数えない）
    days, groups = [], {"top": [], "hi": [], "all": []}
    for fi, p in enumerate(paths):
        try:
            df = pd.read_csv(p)
        except (OSError, ValueError):
            continue
        if "Pick_Score" not in df.columns:
            continue
        d = os.path.basename(p)[10:18]
        day = date(int(d[:4]), int(d[4:6]), int(d[6:]))
        ts = pd.Timestamp(day)
        rows = [r for r in df.to_dict("records") if pd.notna(r.get("Pick_Score"))]
        rows.sort(key=lambda r: (-float(r["Pick_Score"]), -(_f(r.get("RS_Rank")) or 0)))
        top_t = {str(r["Ticker"]) for r in rows[:n]}
        shown = []
        for r in rows:
            t = str(r["Ticker"])
            s = score(r, day)
            if not s or not s.get("pivot"):
                continue
            if t not in cache:
                cache[t] = _arrays(t, close, high, low)
            a = cache[t]
            if a is None:
                continue
            idx, c, h, lw = a
            i = idx.get_indexer([ts])[0]
            if i < 0:
                continue
            res = live_trade(c, h, lw, int(i), float(s["pivot"]))
            res = dict(res, t=t, score=int(r["Pick_Score"]), pivot=s["pivot"])
            for g, on in (("top", t in top_t), ("hi", r["Pick_Score"] >= PICK_MIN), ("all", True)):
                if not on:
                    continue
                if fi - last[g].get(t, -10**6) < REPICK_DAYS:
                    continue
                last[g][t] = fi
                groups[g].append(res)
            if t in top_t:
                shown.append(res)
        if shown:
            days.append({"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "picks": shown})
    days.reverse()
    return {"days": days, "groups": groups}


def track_stats(res: list[dict]) -> dict:
    """件数・買えた数・決着した数・勝率・平均損益（保有中は今日の終値で評価）・PF"""
    bought = [x for x in res if "result" in x]
    win = [x["result"] for x in bought if x["result"] > 0]
    loss = [-x["result"] for x in bought if x["result"] <= 0]
    return {
        "n": len(res),
        "bought": len(bought),
        "open": sum(1 for x in bought if x["state"] == "open"),
        "wait": sum(1 for x in res if x["state"] == "wait"),
        "win": round(len(win) / len(bought) * 100) if bought else None,
        "avg": round(sum(x["result"] for x in bought) / len(bought), 2) if bought else None,
        "pf": round(sum(win) / sum(loss), 2) if loss and sum(loss) > 0 else None,
    }
