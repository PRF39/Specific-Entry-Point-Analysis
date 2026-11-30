#!/usr/bin/env python3
"""
vcp.py のテスト（ネットワーク不要・合成データ）

    python test_vcp.py

上昇トレンドのあとに 20% → 10% → 5% と収縮し、最後に 1% ほどのもみ合いをするベースを作り、
「ブレイク待ち」「本日ブレイク」「出来高不足のブレイク」「VCP なし」を判定できるか確かめる。
"""

import sys

import numpy as np
import pandas as pd

import vcp


def _path(points):
    """[(日数, 到達価格), ...] を直線でつないだ終値の列"""
    out = [points[0][1]]
    for days, px in points[1:]:
        out += list(np.linspace(out[-1], px, days + 1)[1:])
    return out


def make(closes, vols):
    idx = pd.bdate_range("2024-01-01", periods=len(closes))
    c = pd.Series(closes, index=idx, dtype="float64")
    return c, c * 1.005, c * 0.995, pd.Series(vols, index=idx, dtype="float64")


# 上昇 → 最高値 100 → 80（-20%）→ 97 → 88（-9%）→ 95 → 91（-4%）→ 94 付近でもみ合い
BASE = _path([(0, 50), (150, 100), (10, 80), (10, 97), (8, 88), (8, 95), (5, 91), (5, 94)])
BASE += [93.8, 94.0, 93.7, 93.9, 93.8]
VOL_NORMAL, VOL_DRY = 1_000_000, 400_000


def base_series():
    vols = [VOL_NORMAL] * (len(BASE) - 5) + [VOL_DRY] * 5    # 直近 5 日は出来高が枯渇
    return BASE[:], vols


def check(name, cond, detail=""):
    print(("[OK] " if cond else "[NG] ") + name + (f"  {detail}" if detail else ""))
    return cond


def main():
    ok = True

    # 1. ブレイク待ち
    c, v = base_series()
    r = vcp.analyze(*make(c, v))
    ok &= check("ブレイク待ち", r and r["status"] == vcp.NEAR, str(r))
    d = r["depths"] if r else []
    ok &= check("収縮は 4 回（最後のもみ合いを含む）で小さくなっている",
                len(d) == 4 and all(d[i] > d[i + 1] for i in range(3)), str(d))
    ok &= check("ピボットは最後のもみ合いの高値（約 94.5）", r and 94 <= r["pivot"] <= 95, str(r and r["pivot"]))
    ok &= check("条件 4 つすべて合格", r and r["checks"]["period"] and r["checks"]["shrink"]
                and r["checks"]["dryup"] and r["checks"]["depth"], str(r and r["checks"]))
    pivot = r["pivot"]

    # 2. 本日ブレイク（ピボット超え + 出来高 2 倍）
    c, v = base_series()
    r = vcp.analyze(*make(c + [pivot * 1.02], v + [2_000_000]))
    ok &= check("本日ブレイク", r and r["status"] == vcp.BREAKOUT, str(r))
    ok &= check("ブレイク日の出来高比が出る", r and r["breakout_vol_pct"] and r["breakout_vol_pct"] >= 140,
                str(r and r["breakout_vol_pct"]))

    # 3. 出来高不足のブレイク
    c, v = base_series()
    r = vcp.analyze(*make(c + [pivot * 1.02], v + [1_000_000]))
    ok &= check("出来高不足のブレイク", r and r["status"] == vcp.LOWVOL_BREAKOUT, str(r))

    # 4. 出来高が枯れていなければブレイク待ちにならない
    c, _ = base_series()
    r = vcp.analyze(*make(c, [VOL_NORMAL] * len(c)))
    ok &= check("出来高が枯渇していない → 該当なし", r and r["status"] == vcp.NONE
                and r["checks"]["dryup"] is False, str(r))

    # 5. 一本調子の上昇（ベースなし）
    c = _path([(0, 50), (200, 100)])
    r = vcp.analyze(*make(c, [VOL_NORMAL] * len(c)))
    ok &= check("ベースなし → 該当なし", r and r["status"] == vcp.NONE, str(r))

    # 6. CSV 用の文字列
    ok &= check("checks_str", vcp.checks_str({"period": True, "shrink": False, "dryup": True,
                                               "depth": True, "volume": None}) == "1011-")

    print("\nすべて合格" if ok else "\n失敗あり")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
