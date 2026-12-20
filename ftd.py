#!/usr/bin/env python3
"""
フォロースルー日（FTD）と売り抜け日（ディストリビューション）の判定

指数（S&P500・NASDAQ総合）ごとに、1 日ずつ次の状態をたどる。
  correction  調整中。安値を探している
  rally       反発の試し。安値のあと最初に上げて終えた日を 1 日目と数える（安値を割ったら数え直し）
  confirmed   FTD が出た。反発 4 日目以降に、前日より多い出来高で FTD_GAIN % 以上上げて終えた日
confirmed が終わる（調整に戻る）条件
  - FTD の日の安値を終値で割った（FTD の失敗）
  - FTD 以降の高値（終値）から CORRECTION % 以上下げた
売り抜け日: 前日より多い出来高で DIST_DROP % 以上下げて終えた日。DIST_WINDOW 営業日で時効、
  その日の終値から DIST_EXPIRE % 以上上げたら消す。confirmed の間は FTD より後の日だけを数える

しきい値は一般に使われている値で、検証で選んだものではない。10 年の検証（backtest_ftd.py、results/backtest_ftd.md）では
FTD の有無でブレイクの成績に差がなく、基準を変えると優劣も入れ替わった。画面では参考表示だけに使う。
"""

from dataclasses import dataclass

import pandas as pd

FTD_MIN_DAY  = 4       # 反発の何日目から FTD と認めるか
FTD_GAIN     = 1.25    # FTD に必要な上昇率（%）
CORRECTION   = 8.0     # 高値からこれだけ下げたら調整入り（%）
DIST_DROP    = 0.2     # 売り抜け日とみなす下落率（%）
DIST_WINDOW  = 25      # 売り抜け日を数える期間（営業日）
DIST_EXPIRE  = 5.0     # 売り抜け日の終値からこれだけ上げたら数えない（%）

INDEXES = ("^GSPC", "^IXIC")


@dataclass(frozen=True)
class Rule:
    gain: float = FTD_GAIN
    min_day: int = FTD_MIN_DAY
    correction: float = CORRECTION


def states(df: pd.DataFrame, rule: Rule = Rule()) -> pd.DataFrame:
    """df: Close / Low / Volume（日付順）。その日の終値までで分かる状態を 1 日 1 行で返す。
    列: state, day（反発の日数）, ftd_date, ftd_low, since（FTD からの営業日数）, dist（売り抜け日の数）, dist_dates, failed"""
    df = df[["Close", "Low", "Volume"]].dropna(subset=["Close", "Low"])
    c, lo, v = (df[k].to_numpy("float64") for k in ("Close", "Low", "Volume"))
    idx = df.index
    # 最初は上昇中とみなす（FTD の日付は無し）
    state, peak, low, day = "confirmed", c[0] if len(c) else 0.0, 0.0, 0
    ftd_i, failed = None, False
    dist: list[int] = []
    rows = []
    for i in range(len(c)):
        up_vol = i > 0 and v[i] > v[i - 1] > 0
        chg = (c[i] / c[i - 1] - 1) * 100 if i else 0.0
        dist = [k for k in dist if i - k < DIST_WINDOW and c[i] < c[k] * (1 + DIST_EXPIRE / 100)]
        if up_vol and chg <= -DIST_DROP:
            dist.append(i)
        if state == "confirmed":
            peak = max(peak, c[i])
            broke = ftd_i is not None and c[i] < lo[ftd_i]
            if broke or c[i] <= peak * (1 - rule.correction / 100):
                state, failed, low, day, ftd_i = "correction", broke, lo[i], 0, None
        elif lo[i] < low:                   # 安値を更新 → 数え直し。その日に上げて終えれば 1 日目
            low = lo[i]
            day = 1 if chg > 0 else 0
            state = "rally" if day else "correction"
        elif day == 0:
            if chg > 0:
                state, day = "rally", 1
        else:
            day += 1
            if day >= rule.min_day and chg >= rule.gain and up_vol:
                state, ftd_i, peak, failed, dist = "confirmed", i, c[i], False, []
        rows.append({
            "state": state, "day": day if state == "rally" else 0,
            "ftd_date": idx[ftd_i] if ftd_i is not None else None,
            "ftd_low": float(lo[ftd_i]) if ftd_i is not None else None,
            "since": i - ftd_i if ftd_i is not None else None,
            "dist": len(dist), "dist_dates": [idx[k] for k in dist], "failed": failed,
        })
    return pd.DataFrame(rows, index=idx)



def combine(last: dict) -> dict:
    """指数ごとの今日の状態（states の最後の行）を 1 つにまとめる。
    どちらかの指数で FTD が有効なら有効とし、日数と売り抜け日は FTD が新しいほうの指数を使う"""
    on = {k: r for k, r in last.items() if r["state"] == "confirmed"}
    k = min(on, key=lambda x: on[x]["since"] if pd.notna(on[x]["since"]) else 10**6) if on else None
    r = on[k] if on else None
    return {"conf": bool(on), "index": k, "since": r["since"] if on else None, "dist": r["dist"] if on else None}


# ── ③ ブレイクした銘柄が、その後も上昇を続けているか ─────────────────────
BRK_HIGH_DAYS = 60     # 3 か月高値（直前 3 日を除く。picks.py と同じ）
BRK_SKIP      = 3
BRK_DEDUP     = 10     # 同じ銘柄は 10 営業日に 1 回だけ数える
BRK_FROM      = 5      # 何営業日前のブレイクから数えるか（出たばかりはまだ判定できない）
BRK_TO        = 20     # 何営業日前のブレイクまで数えるか


def breakouts(close: pd.DataFrame, high: pd.DataFrame, ok: pd.DataFrame) -> pd.DataFrame:
    """トレンドテンプレート通過中（ok）の銘柄が、終値で 3 か月高値を上抜けた日が True の表"""
    pivot = high.shift(BRK_SKIP).rolling(BRK_HIGH_DAYS).max()
    above = close > pivot
    raw = above & ~above.shift(1, fill_value=False) & ok.reindex_like(close).fillna(False).astype(bool)
    recent = raw.astype("float32").shift(1).rolling(BRK_DEDUP, min_periods=1).sum().fillna(0) > 0
    return raw & ~recent


def follow_through(close: pd.DataFrame, brk: pd.DataFrame) -> pd.DataFrame:
    """各日について、BRK_FROM〜BRK_TO 営業日前にブレイクした銘柄の、その日の成績。
    列: n（件数）, up（ブレイクした日の終値より上の数）, up_pct（その割合）, gain（平均の騰落率 %）"""
    n = up = total = 0
    for k in range(BRK_FROM, BRK_TO + 1):
        chg = (close / close.shift(k) - 1).where(brk.shift(k, fill_value=False))
        n = n + chg.notna().sum(axis=1)
        up = up + (chg > 0).sum(axis=1)
        total = total + chg.sum(axis=1)
    out = pd.DataFrame({"n": n, "up": up})
    has = out["n"].where(out["n"] > 0)
    out["up_pct"] = out["up"] / has * 100
    out["gain"] = total / has * 100
    return out
