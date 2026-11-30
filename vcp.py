#!/usr/bin/env python3
"""
VCP（ボラティリティ収縮パターン）の自動判定

トレンドテンプレート通過銘柄について、日足の高値・安値・終値・出来高から
ベース（もみ合い）と収縮を機械的に検出し、買い場（ピボット）までの距離を出す。

判定ルール（しきい値は下の定数）
  ① ベース期間 5 週間以上、収縮 2 回以上
  ② 最後の収縮が最初の収縮の半分以下、かつ回を追うごとにおおむね小さくなっている
  ③ 直近の出来高が枯渇（直近 5 日平均が 50 日平均の 60% 以下）
  ＋ 最初の収縮が 35% 以下、最後の収縮が 10% 以下（深すぎる・締まっていないベースを除く）
  ④ ブレイク日の出来高が 50 日平均の 1.4 倍以上（ブレイクした日にだけ判定）

ベースの始点は直近 1 年の最高値（そこから右側がもみ合い）。
収縮は「山 → 谷」の下落で、値動きの荒さに応じた幅（SWING_MIN_PCT か、日々の値幅の
SWING_RANGE_MULT 倍の大きいほう）以上の上げ下げを山・谷として数える。
ピボットは最後の収縮の山（ここを上抜けたら買い）。

機械的な判定なので、いびつな形のチャートは見落とし・誤検出がある。
「チャートを見る銘柄を絞り込む」ための目安として使い、最終判断はチャートで確認する。
"""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

# ── しきい値 ────────────────────────────────────────────────
LOOKBACK_DAYS     = 260    # ベースの始点（最高値）を探す期間（約 1 年）
MIN_BASE_DAYS     = 25     # ① ベース期間 5 週間以上
MIN_CONTRACTIONS  = 2      # ① 収縮 2 回以上
LAST_VS_FIRST     = 0.5    # ② 最後の収縮 ≦ 最初の収縮 × 0.5
STEP_TOLERANCE    = 1.25   # ② それまでの最小の収縮より 25% までの拡大は「おおむね縮小」とみなす
DRYUP_DAYS        = 5      # ③ 直近 5 日の平均出来高
DRYUP_RATIO       = 0.60   # ③ 50 日平均の 60% 以下で「枯渇」
MAX_FIRST_DEPTH   = 35.0   # 最初の収縮は 35% 以下
MAX_LAST_DEPTH    = 10.0   # 最後の収縮は 10% 以下（右側が締まっている）
BREAKOUT_VOL      = 1.40   # ④ ブレイク日の出来高 ≧ 50 日平均 × 1.4
NEAR_PIVOT_PCT    = 5.0    # ピボットまで 5% 以内を「ブレイク待ち」とする（ブレイク後も +5% までは買える範囲）
SWING_MIN_PCT     = 4.0    # 山・谷とみなす最小の上げ下げ幅（%）
SWING_RANGE_MULT  = 1.5    # 値動きの荒い銘柄は「日々の平均値幅 × 1.5」まで広げる
TIGHT_MIN_BARS    = 3      # 直近の高値から 3 日以上たっていれば、その押しを最後の収縮として数える
AVG_VOL_DAYS      = 50

# 状態（数字が大きいほど買い場に近い。並べ替えに使う）
BREAKOUT, NEAR, LOWVOL_BREAKOUT, FORMING, NONE = 4, 3, 2, 1, 0
STATUS_LABEL = {
    BREAKOUT:        "本日ブレイク",
    NEAR:            "ブレイク待ち",
    LOWVOL_BREAKOUT: "出来高不足のブレイク",
    FORMING:         "VCP形成中",
    NONE:            "",
}
# CSV に書く英語のキー（CSV は英語、表示だけ日本語にする方針）
STATUS_KEY = {
    BREAKOUT:        "breakout",
    NEAR:            "near_pivot",
    LOWVOL_BREAKOUT: "breakout_low_volume",
    FORMING:         "forming",
    NONE:            "",
}
STATUS_FROM_KEY = {v: k for k, v in STATUS_KEY.items()}
# 条件の並び（CSV の VCP_Checks 列は 1=合格 / 0=不合格 / -=判定なし をこの順に並べた文字列）
CHECKS = ("period", "shrink", "dryup", "depth", "volume")


def checks_str(checks: dict) -> str:
    return "".join("-" if checks.get(k) is None else "1" if checks[k] else "0" for k in CHECKS)


@dataclass
class Base:
    days: int = 0                                   # ベースの営業日数
    depths: list = field(default_factory=list)      # 各収縮の深さ（%）
    pivot: float | None = None                      # 最後の収縮の山
    dryup: float | None = None                      # 直近 5 日平均出来高 / 50 日平均
    avg_vol: float | None = None                    # 50 日平均出来高
    checks: dict = field(default_factory=dict)      # 条件名 → bool

    @property
    def valid(self) -> bool:
        return bool(self.checks) and all(self.checks.values())


def _contractions(h: np.ndarray, l: np.ndarray, s: int, e: int, r: float) -> tuple[list, float]:
    """
    s（ベース始点の最高値）から e までの収縮を数える。
    返り値: ([(山, 谷), ...], ピボット)
    """
    out = []
    peak, low = float(h[s]), np.inf
    hi, hi_i = None, None
    down = True
    for i in range(s + 1, e + 1):
        if down:
            if l[i] < low:
                low = float(l[i])
            # 山から r 以上下げ、谷から r 以上戻したら 1 回の収縮が完了
            if low <= peak * (1 - r) and h[i] >= low * (1 + r):
                out.append((peak, low))
                down, hi, hi_i = False, float(h[i]), i
        else:
            if h[i] > hi:
                hi, hi_i = float(h[i]), i
            elif l[i] <= hi * (1 - r):
                peak, low, down = hi, float(l[i]), True

    if down:
        # 収縮の途中（下げている最中 or 始点からまだ大きく下げていない）
        if low < np.inf:
            out.append((peak, low))
        return out, peak

    # 戻りの途中: 直近の高値から数日たっていれば、その小さな押しを最後の収縮とする
    if e - hi_i >= TIGHT_MIN_BARS:
        out.append((hi, float(l[hi_i + 1 : e + 1].min())))
        return out, hi
    # 戻りの最中（高値更新中）: 直前の山を超えていなければ、その山がピボット
    return out, max(hi, peak)


def _base_at(c: np.ndarray, h: np.ndarray, l: np.ndarray, v: np.ndarray, e: int) -> Base:
    """e 日目（インデックス）時点のベースを調べる"""
    b = Base()
    if e < AVG_VOL_DAYS:
        return b
    avg_vol = float(v[e - AVG_VOL_DAYS + 1 : e + 1].mean())
    if avg_vol > 0:
        b.avg_vol = avg_vol
        b.dryup = float(v[e - DRYUP_DAYS + 1 : e + 1].mean()) / avg_vol

    w0 = max(0, e - LOOKBACK_DAYS + 1)
    s = w0 + int(np.argmax(h[w0 : e + 1]))
    b.days = e - s
    if b.days < 2:
        # 今日が高値 = ベースがまだ無い
        b.pivot = float(h[e])
        b.checks = {"period": False, "shrink": False, "dryup": False, "depth": False}
        return b

    rng = (h[e - 49 : e + 1] - l[e - 49 : e + 1]) / np.maximum(c[e - 49 : e + 1], 1e-9)
    r = max(SWING_MIN_PCT / 100, SWING_RANGE_MULT * float(np.nanmean(rng)))
    pairs, pivot = _contractions(h, l, s, e, r)
    b.pivot = float(pivot)
    b.depths = [round((p - t) / p * 100, 1) for p, t in pairs if p > 0]

    # ベース序盤の小さな揺れは数えず、最も深い収縮から右側を VCP の収縮とみなす
    if b.depths:
        b.depths = b.depths[int(np.argmax(b.depths)):]
    d = b.depths
    shrink = (
        len(d) >= 2
        and d[-1] <= d[0] * LAST_VS_FIRST
        # 「それまでで一番小さい収縮」より 25% 以上深い押しが出たら縮小していないとみなす
        and all(d[i] <= min(d[:i]) * STEP_TOLERANCE for i in range(1, len(d)))
    )
    b.checks = {
        "period": b.days >= MIN_BASE_DAYS and len(d) >= MIN_CONTRACTIONS,
        "shrink": shrink,
        "dryup":  b.dryup is not None and b.dryup <= DRYUP_RATIO,
        "depth":  bool(d) and d[0] <= MAX_FIRST_DEPTH and d[-1] <= MAX_LAST_DEPTH,
    }
    return b


def analyze(close: pd.Series, high: pd.Series | None, low: pd.Series | None,
            volume: pd.Series | None) -> dict | None:
    """
    1 銘柄の VCP 判定。返り値（すべて表示用）:
      status        状態コード（BREAKOUT / NEAR / LOWVOL_BREAKOUT / FORMING / NONE）
      pivot         ピボット価格
      pivot_pct     終値のピボット比（%）。マイナス = ピボットの下（あと何 % で抜けるか）
      depths        各収縮の深さ（%）
      base_weeks    ベースの期間（週）
      dryup_pct     直近 5 日平均出来高の 50 日平均比（%）
      breakout_vol_pct  ブレイク日の出来高の 50 日平均比（%）。ブレイクした日のみ
      checks        {"period", "shrink", "dryup", "depth", "volume"} → True / False / None
    """
    if volume is None or len(close) < AVG_VOL_DAYS + 2:
        return None
    idx = close.index
    c = close.to_numpy(dtype="float64")
    h = (high.reindex(idx) if high is not None else close).fillna(close).to_numpy(dtype="float64")
    l = (low.reindex(idx) if low is not None else close).fillna(close).to_numpy(dtype="float64")
    v = volume.reindex(idx).fillna(0).to_numpy(dtype="float64")
    n = len(c)
    today = float(c[-1])

    # 昨日までのベースを今日の終値が上抜けた → ブレイク（出来高は昨日までの 50 日平均と比べる）
    prev = _base_at(c, h, l, v, n - 2)
    if prev.valid and prev.pivot and today > prev.pivot:
        vol_ratio = float(v[-1]) / prev.avg_vol if prev.avg_vol else None
        vol_ok = vol_ratio is not None and vol_ratio >= BREAKOUT_VOL
        return _result(BREAKOUT if vol_ok else LOWVOL_BREAKOUT, prev, today,
                       dict(prev.checks, volume=vol_ok), vol_ratio)

    now = _base_at(c, h, l, v, n - 1)
    if not now.pivot:
        return None
    status = NONE
    if now.valid:
        dist = (now.pivot / today - 1) * 100
        status = NEAR if dist <= NEAR_PIVOT_PCT else FORMING
    return _result(status, now, today, dict(now.checks, volume=None), None)


def _result(status: int, b: Base, today: float, checks: dict, vol_ratio: float | None) -> dict:
    return {
        "status":           status,
        "pivot":            round(b.pivot, 2) if b.pivot else None,
        "pivot_pct":        round((today / b.pivot - 1) * 100, 1) if b.pivot else None,
        "depths":           b.depths,
        "base_weeks":       round(b.days / 5, 1),
        "dryup_pct":        round(b.dryup * 100) if b.dryup is not None else None,
        "breakout_vol_pct": round(vol_ratio * 100) if vol_ratio is not None else None,
        "checks":           checks,
    }


def sort_key(status: int, pivot_pct: float | None, n_ok: int) -> float | None:
    """
    「買い場に近い順」の並べ替えキー（大きいほど上位）
    状態 → 満たした条件の数 → ピボットに近い順
    """
    if pivot_pct is None:
        return None
    return status * 1000 + n_ok * 100 - min(abs(pivot_pct), 99)
