#!/usr/bin/env python3
"""
VCP（ボラティリティ収縮パターン）の自動判定

トレンドテンプレート通過銘柄について、日足の高値・安値・終値・出来高から
ベース（もみ合い）と収縮を機械的に検出し、買い場（ピボット）までの距離を出す。

判定ルール（しきい値は下の定数）
  ① ベース期間 5 週間以上、収縮 2 回以上
  ② 最後の収縮が最初の収縮の半分以下、かつ回を追うごとにおおむね小さくなっている
  ③ 直近の出来高が枯渇（直近 10 日平均が 50 日平均の 80% 以下）
  ＋ 最初の収縮が 35% 以下、最後の収縮が 10% 以下（深すぎる・締まっていないベースを除く）
  ④ ブレイク日の出来高が 50 日平均以上（ブレイクした日にだけ判定）

③④ のしきい値は過去 10 年の検証（backtest_vcp.py）で決めた。当初の「5 日平均 60% 以下・1.4 倍以上」は
10 年で 36 件しか該当せず、厳しくしても成績は良くならなかったため、候補が出る水準までゆるめている。

直近 5 営業日以内のブレイクも拾い、今の株価がピボット〜+5% の買える範囲にあるか、
伸びすぎ（+5% 超）か、ピボットを割り込んだ（だまし）かを区別する。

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
DRYUP_DAYS        = 10     # ③ 直近 10 日の平均出来高
DRYUP_RATIO       = 0.80   # ③ 50 日平均の 80% 以下で「枯渇」
MAX_FIRST_DEPTH   = 35.0   # 最初の収縮は 35% 以下
MAX_LAST_DEPTH    = 10.0   # 最後の収縮は 10% 以下（右側が締まっている）
BREAKOUT_VOL      = 1.00   # ④ ブレイク日の出来高 ≧ 50 日平均
NEAR_PIVOT_PCT    = 5.0    # ピボットまで 5% 以内を「ブレイク待ち」とする（ブレイク後も +5% までは買える範囲）
RECENT_DAYS       = 5      # 何営業日前までのブレイクを「直近ブレイク」として表示するか
SWING_MIN_PCT     = 4.0    # 山・谷とみなす最小の上げ下げ幅（%）
SWING_RANGE_MULT  = 1.5    # 値動きの荒い銘柄は「日々の平均値幅 × 1.5」まで広げる
TIGHT_MIN_BARS    = 3      # 直近の高値から 3 日以上たっていれば、その押しを最後の収縮として数える
AVG_VOL_DAYS      = 50

# 状態（数字が大きいほど買い場に近い。並べ替えに使う）
BREAKOUT        = 7   # 今日ピボットを上抜け、出来高も合格
RECENT          = 6   # 1〜5 日前にブレイクし、今もピボット〜+5% の買える範囲
NEAR            = 5   # ブレイク待ち（ピボットまで 5% 以内）
LOWVOL_BREAKOUT = 4   # ブレイクしたが出来高不足
EXTENDED        = 3   # 直近ブレイク後に +5% を超えて上昇（買い場は過ぎた）
FORMING         = 2   # VCP の形はあるが、ピボットまで 5% 超
FAILED          = 1   # 直近ブレイク後にピボットを割り込んだ（だましの可能性）
NONE            = 0
STATUS_LABEL = {
    BREAKOUT:        "本日ブレイク",
    RECENT:          "直近ブレイク",
    NEAR:            "ブレイク待ち",
    LOWVOL_BREAKOUT: "出来高不足のブレイク",
    EXTENDED:        "ブレイク後 +5%超",
    FORMING:         "VCP形成中",
    FAILED:          "ピボット割れ",
    NONE:            "",
}
# CSV に書く英語のキー（CSV は英語、表示だけ日本語にする方針）
STATUS_KEY = {
    BREAKOUT:        "breakout",
    RECENT:          "recent_breakout",
    NEAR:            "near_pivot",
    LOWVOL_BREAKOUT: "breakout_low_volume",
    EXTENDED:        "extended",
    FORMING:         "forming",
    FAILED:          "failed_breakout",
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
      status        状態コード（BREAKOUT / RECENT / NEAR / LOWVOL_BREAKOUT / EXTENDED / FORMING / FAILED / NONE）
      breakout_days 何営業日前にブレイクしたか（0 = 今日）。ブレイクしていなければ None
      pivot         ピボット価格
      pivot_pct     終値のピボット比（%）。マイナス = ピボットの下（あと何 % で抜けるか）
      depths        各収縮の深さ（%）
      base_weeks    ベースの期間（週）
      dryup_pct     直近 5 日平均出来高の 50 日平均比（%）
      breakout_vol_pct  ブレイク日の出来高の 50 日平均比（%）。ブレイクした銘柄のみ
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

    # 直近 RECENT_DAYS 日のブレイクを古い順に探す。
    # d 日目の終値が「前日までのベース」のピボットを上抜けたらブレイク（出来高は前日までの 50 日平均と比べる）。
    # 古い順に見るのは、ブレイク翌日以降の上昇を「新しいブレイク」と数えないため。
    for k in range(min(RECENT_DAYS, n - AVG_VOL_DAYS - 3), -1, -1):
        d = n - 1 - k
        prev = _base_at(c, h, l, v, d - 1)
        if not (prev.valid and prev.pivot and c[d] > prev.pivot):
            continue
        vol_ratio = float(v[d]) / prev.avg_vol if prev.avg_vol else None
        vol_ok = vol_ratio is not None and vol_ratio >= BREAKOUT_VOL
        pct = (today / prev.pivot - 1) * 100
        if k == 0:
            status = BREAKOUT if vol_ok else LOWVOL_BREAKOUT
        elif pct < 0:
            status = FAILED
        elif pct > NEAR_PIVOT_PCT:
            status = EXTENDED
        else:
            status = RECENT if vol_ok else LOWVOL_BREAKOUT
        return _result(status, prev, today, dict(prev.checks, volume=vol_ok), vol_ratio, k)

    now = _base_at(c, h, l, v, n - 1)
    if not now.pivot:
        return None
    status = NONE
    if now.valid:
        dist = (now.pivot / today - 1) * 100
        status = NEAR if dist <= NEAR_PIVOT_PCT else FORMING
    return _result(status, now, today, dict(now.checks, volume=None), None)


def _result(status: int, b: Base, today: float, checks: dict, vol_ratio: float | None,
            breakout_days: int | None = None) -> dict:
    return {
        "status":           status,
        "breakout_days":    breakout_days,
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


# ── 何回目のベースか（ステージ 2 の上昇が始まってから）─────────────────────
# ミネルヴィニ・オニールは 1〜2 回目のベースを重く見る（3 回目は注意、4 回目以降は失敗しやすい）。
# 終値だけで機械的に数える:
#   始点 … 最後に「200 日線を下回り、200 日線も下向き」だった日（ステージ 1・4 の終わり）。無ければデータの最安値の日
#   ベース … 高値から BASE_MIN_DEPTH% 以上下げ、BASE_MIN_DAYS 日以上たってから、その高値を終値で上抜けたもの
#   前のベースの安値を割り込んだベースは 1 回目に数え直す（オニールの数え方）
BASE_MIN_DEPTH    = 8.0    # ベースとみなす下げ幅（高値から %、終値）
BASE_MIN_DAYS     = 25     # ベースとみなす期間（高値から上抜けまで 5 週間以上）
BASE_FORM_DAYS    = 10     # 今が高値から 2 週間以上たっていれば「次のベースを形成中」として数える
MA_LONG           = 200


def base_count(close: pd.Series) -> int | None:
    """今のベース（形成中なら形成中のベース、高値更新中なら直前に上抜けたベース）が何回目か。
    ステージ 2 の最初の上昇の途中（まだベースが無い）なら 0。データが足りなければ None"""
    c = close.dropna().to_numpy(dtype="float64")
    n = len(c)
    if n < MA_LONG + 30:
        return None
    ma = pd.Series(c).rolling(MA_LONG).mean().to_numpy()
    start = int(np.argmin(c))
    for i in range(n - 1, MA_LONG + 20 - 1, -1):
        if c[i] < ma[i] and ma[i] <= ma[i - 20]:
            start = max(start, i)
            break
    count, prev_low = 0, None
    pk, pk_i, low = c[start], start, c[start]
    for i in range(start + 1, n):
        if c[i] > pk:
            if (1 - low / pk) * 100 >= BASE_MIN_DEPTH and i - pk_i >= BASE_MIN_DAYS:
                count = 1 if prev_low is not None and low < prev_low else count + 1
                prev_low = low
            pk, pk_i, low = c[i], i, c[i]
        else:
            low = min(low, c[i])
    # 今、高値の下でもみ合っていれば、それは次のベース
    if c[-1] < pk and ((1 - low / pk) * 100 >= BASE_MIN_DEPTH or n - 1 - pk_i >= BASE_FORM_DAYS):
        return 1 if prev_low is not None and low < prev_low else count + 1
    return count
