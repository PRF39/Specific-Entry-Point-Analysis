#!/usr/bin/env python3
"""
VCP 判定の検証（過去データでの答え合わせ）

過去の各日について「トレンドテンプレート通過中の銘柄が、前日までのベースのピボットを終値で上抜けた」
場面（ブレイク）を再現し、その後の値動きを集計する。判定ルール（vcp.py のしきい値）を変えた場合に
成績がどう変わるかを比べ、しきい値が厳しすぎ / 甘すぎないかを数字で確かめる。

成績の測り方（ミネルヴィニ流の損切り 8%・利益目標 20% を想定）
  - ブレイク日の終値で買う
  - その後 HOLD_DAYS 営業日のうちに、先に安値が -8% に達したら損切り（-8%）、
    先に高値が +20% に達したら利確（+20%）。同じ日に両方なら損切りとみなす（保守的）
  - どちらにも達しなければ HOLD_DAYS 日後の終値で手じまい

注意
  - 銘柄リストは「今上場している銘柄」なので、上場廃止になった銘柄は含まれない（成績は実際より良く出やすい）
  - 手数料・スリッページは含めない。比較の目安として使う

    python backtest_vcp.py                    # 全米株・5 年分（ダウンロードに 10〜30 分）
    python backtest_vcp.py --limit 500        # 銘柄を絞って試す
    python backtest_vcp.py --cache prices.pkl # 株価を保存して 2 回目以降は再利用
"""

import argparse
import logging
import os
import pickle
import random
import sys
from datetime import datetime

import numpy as np
import pandas as pd

import market_data
import vcp

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger(__name__)

HOLD_DAYS   = 60      # 最大保有日数
STOP_PCT    = 8.0     # 損切り
TARGET_PCT  = 20.0    # 利益目標
DEDUP_DAYS  = 10      # 同じ銘柄のブレイクは 10 営業日以内なら 1 回として数える
MIN_HISTORY = 260     # 52 週高値・RS（252 日前）の計算に必要
BASELINE_N  = 30000   # 比較用: トレンドテンプレート通過日からランダムに選ぶ件数

REPORT_MD  = "results/backtest_vcp.md"
EVENTS_CSV = "results/backtest_vcp_events.csv"


# ────────────────────────────────────────────────────────────
# データ
# ────────────────────────────────────────────────────────────

def load_prices(period: str, limit: int | None, cache: str | None) -> dict:
    if cache and os.path.exists(cache):
        log.info(f"キャッシュから読み込み: {cache}")
        with open(cache, "rb") as f:
            return pickle.load(f)
    tickers = market_data.get_tickers()["symbol"].tolist()
    if limit:
        random.seed(0)
        tickers = sorted(random.sample(tickers, min(limit, len(tickers))))
    market_data.PERIOD = period
    close, volume, high, low = market_data.fetch_prices(tickers, min_bars=MIN_HISTORY + HOLD_DAYS)
    data = {"close": close, "volume": volume, "high": high, "low": low, "period": period,
            "spx": _fetch_spx(period)}
    if cache:
        with open(cache, "wb") as f:
            pickle.dump(data, f)
    return data


def _fetch_spx(period: str) -> pd.Series | None:
    """地合いの判定用に S&P500 を取得"""
    market_data.PERIOD = period
    return market_data.fetch_indexes().get("^GSPC")


def market_regime(spx: pd.Series | None) -> pd.Series | None:
    """S&P500 が 200 日線より上 かつ 200 日線が上向き（1 か月前より上）なら True"""
    if spx is None:
        return None
    ma200 = spx.rolling(200).mean()
    return (spx > ma200) & (ma200 > ma200.shift(20))


def trend_template_mask(close: pd.DataFrame, volume: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """各日・各銘柄がトレンドテンプレート（screening.py と同じ 8 条件 + 流動性）を満たすか"""
    c = close
    ma50, ma150, ma200 = (c.rolling(n).mean() for n in (50, 150, 200))
    hi52, lo52 = c.rolling(252).max(), c.rolling(252).min()
    score = sum(w * (c / c.shift(k) - 1) for k, w in ((63, 0.4), (126, 0.2), (189, 0.2), (252, 0.2))) * 100
    score = score.where(c.shift(252) > 0)
    rank = score.rank(axis=1, pct=True) * 100
    avg_vol = volume.rolling(50).mean()
    ok = (
        (c > ma150) & (c > ma200) & (ma150 > ma200) & (ma200 > ma200.shift(20))
        & (ma50 > ma150) & (ma50 > ma200) & (c > ma50)
        & (c >= lo52 * 1.30) & (c >= hi52 * 0.75) & (rank >= 80)
        & (c >= 10) & (avg_vol >= 200_000)
    )
    return ok, rank


# ────────────────────────────────────────────────────────────
# ブレイクの再現と成績
# ────────────────────────────────────────────────────────────

def outcome(c: np.ndarray, h: np.ndarray, l: np.ndarray, t: int) -> dict | None:
    """t 日目の終値で買った場合の結果"""
    n = len(c)
    if t + HOLD_DAYS >= n:
        return None
    entry = c[t]
    stop, target = entry * (1 - STOP_PCT / 100), entry * (1 + TARGET_PCT / 100)
    for i in range(t + 1, t + HOLD_DAYS + 1):
        if l[i] <= stop:
            return {"result": -STOP_PCT, "exit": "stop", "days": i - t}
        if h[i] >= target:
            return {"result": TARGET_PCT, "exit": "target", "days": i - t}
    return {"result": round((c[t + HOLD_DAYS] / entry - 1) * 100, 2), "exit": "time", "days": HOLD_DAYS}


def _ratio(v: np.ndarray, a: int, b: int, avg: float) -> float | None:
    """v[a:b] の平均出来高 ÷ 50 日平均"""
    return round(float(v[a:b].mean()) / avg, 3) if avg and b > a else None


def find_breakouts(data: dict, ok: pd.DataFrame, rank: pd.DataFrame) -> pd.DataFrame:
    rows = []
    spx = data.get("spx")
    if spx is None:
        spx = _fetch_spx(data.get("period", "5y"))
    regime = market_regime(spx)
    tickers = list(data["close"])
    for j, t in enumerate(tickers):
        if j % 500 == 0:
            log.info(f"  ブレイク検出: {j}/{len(tickers)} 銘柄")
        cs = data["close"][t]
        c = cs.to_numpy("float64")
        h = data["high"][t].reindex(cs.index).fillna(cs).to_numpy("float64")
        l = data["low"][t].reindex(cs.index).fillna(cs).to_numpy("float64")
        v = data["volume"][t].reindex(cs.index).fillna(0).to_numpy("float64")
        mask = ok[t].reindex(cs.index).fillna(False).to_numpy(bool)
        rk = rank[t].reindex(cs.index).to_numpy("float64")
        bull = (regime.reindex(cs.index).ffill().fillna(False).to_numpy(bool)
                if regime is not None else np.zeros(len(cs), bool))
        hi252 = cs.rolling(252).max().to_numpy("float64")
        last = -10**9
        for i in range(MIN_HISTORY, len(c) - HOLD_DAYS):
            # ピボットは前日の終値以上なので、ブレイクは必ず上昇した日
            if not mask[i] or c[i] <= c[i - 1] or i - last < DEDUP_DAYS:
                continue
            b = vcp._base_at(c, h, l, v, i - 1)
            if not b.pivot or c[i] <= b.pivot or b.days < 10 or not b.depths or not b.avg_vol:
                continue
            res = outcome(c, h, l, i)
            if res is None:
                continue
            last = i
            rows.append({
                "date": cs.index[i].strftime("%Y-%m-%d"), "ticker": t,
                "base_days": b.days, "n_contr": len(b.depths),
                "depths": "/".join(f"{d:g}" for d in b.depths),
                "first": b.depths[0], "last": b.depths[-1],
                "dryup": round(b.dryup, 3) if b.dryup is not None else None,
                "vol_ratio": round(float(v[i]) / b.avg_vol, 3),
                "pivot_pct": round((c[i] / b.pivot - 1) * 100, 2),
                "rs_rank": round(float(rk[i]), 1) if rk[i] == rk[i] else None,
                # しきい値の比較用（出来高枯渇の別の測り方・右側の締まり・地合いなど）
                "dry3": _ratio(v, i - 3, i, b.avg_vol),
                "dry10": _ratio(v, i - 10, i, b.avg_vol),
                "drymin": round(min(float(v[j - 5:j].mean()) for j in range(i - 10, i + 1)) / b.avg_vol, 3),
                "tight10": round((h[i - 10:i].max() - l[i - 10:i].min()) / c[i - 1] * 100, 2),
                "from_hi": round((c[i] / hi252[i] - 1) * 100, 2) if hi252[i] == hi252[i] else None,
                "bull": bool(bull[i]),
                "fwd20": round((c[i + 20] / c[i] - 1) * 100, 2),
                **res,
            })
    return pd.DataFrame(rows)


def baseline(data: dict, ok: pd.DataFrame) -> pd.DataFrame:
    """比較用: トレンドテンプレート通過日にランダムに買った場合"""
    pairs = []
    for t in data["close"]:
        cs = data["close"][t]
        m = ok[t].reindex(cs.index).fillna(False).to_numpy(bool)
        idx = np.nonzero(m[MIN_HISTORY : len(cs) - HOLD_DAYS])[0] + MIN_HISTORY
        pairs += [(t, int(i)) for i in idx]
    random.seed(1)
    pairs = random.sample(pairs, min(BASELINE_N, len(pairs)))
    rows = []
    for t, i in pairs:
        cs = data["close"][t]
        c = cs.to_numpy("float64")
        h = data["high"][t].reindex(cs.index).fillna(cs).to_numpy("float64")
        l = data["low"][t].reindex(cs.index).fillna(cs).to_numpy("float64")
        res = outcome(c, h, l, i)
        if res:
            rows.append(res)
    return pd.DataFrame(rows)


# ────────────────────────────────────────────────────────────
# ルール別の集計
# ────────────────────────────────────────────────────────────

def _shrink(depths: str, last_vs_first=vcp.LAST_VS_FIRST, tol=vcp.STEP_TOLERANCE) -> bool:
    d = [float(x) for x in str(depths).split("/") if x]
    return (len(d) >= 2 and d[-1] <= d[0] * last_vs_first
            and all(d[i] <= min(d[:i]) * tol for i in range(1, len(d))))


def rules(ev: pd.DataFrame) -> list[tuple[str, pd.Series]]:
    period = (ev["base_days"] >= vcp.MIN_BASE_DAYS) & (ev["n_contr"] >= vcp.MIN_CONTRACTIONS)
    shrink = ev["depths"].map(_shrink)
    depth = (ev["first"] <= vcp.MAX_FIRST_DEPTH) & (ev["last"] <= vcp.MAX_LAST_DEPTH)
    dry = lambda x: ev["dryup"] <= x                      # noqa: E731
    vol = lambda x: ev["vol_ratio"] >= x                  # noqa: E731
    shape = period & shrink & depth
    cur = shape & dry(vcp.DRYUP_RATIO) & vol(vcp.BREAKOUT_VOL)
    bull = ev["bull"] if "bull" in ev else pd.Series(False, index=ev.index)
    return [
        ("ピボット上抜けすべて（ベースの条件なし）", pd.Series(True, index=ev.index)),
        ("形だけ（期・収・深）", shape),
        (f"★現在の基準（期・収・深・枯{vcp.DRYUP_DAYS}日{vcp.DRYUP_RATIO:.0%}・出{vcp.BREAKOUT_VOL:.1f}倍）", cur),
        ("現在の基準で 枯 を 60% に（厳しく）", shape & dry(0.60) & vol(vcp.BREAKOUT_VOL)),
        ("現在の基準から 枯 を外す", shape & vol(vcp.BREAKOUT_VOL)),
        ("現在の基準で 出 を 1.4 倍に（厳しく）", shape & dry(vcp.DRYUP_RATIO) & vol(1.4)),
        ("現在の基準から 出 を外す", shape & dry(vcp.DRYUP_RATIO)),
        ("現在の基準 ＋ 地合い良好（S&P500 が上向きの 200 日線より上）", cur & bull),
        ("現在の基準 ＋ RS 90 以上", cur & (ev["rs_rank"] >= 90)),
        ("現在の基準 ＋ ピボット +3% 以内で買えた", cur & (ev["pivot_pct"] <= 3)),
    ]


def stats(df: pd.DataFrame) -> dict:
    n = len(df)
    if not n:
        return {"件数": 0}
    r = df["result"]
    win, loss = r[r > 0], r[r <= 0]
    pf = win.sum() / -loss.sum() if loss.sum() < 0 else float("inf")
    return {
        "件数":         n,
        "+20%到達":     f"{(df['exit'] == 'target').mean():.0%}",
        "-8%損切り":    f"{(df['exit'] == 'stop').mean():.0%}",
        "勝率":         f"{(r > 0).mean():.0%}",
        "平均損益":     f"{r.mean():+.2f}%",
        "中央値":       f"{r.median():+.2f}%",
        "PF":           f"{pf:.2f}",
        "平均保有日数": f"{df['days'].mean():.0f}",
    }


def to_md(rows: list[dict]) -> str:
    cols = list(rows[0].keys())
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    out += ["| " + " | ".join(str(r.get(c, "")) for c in cols) + " |" for r in rows]
    return "\n".join(out)


def report(ev: pd.DataFrame, base: pd.DataFrame, period: str, n_tickers: int) -> str:
    lines = [
        "# VCP 判定の検証（過去データでの答え合わせ）",
        "",
        f"- 作成: {datetime.utcnow():%Y-%m-%d %H:%M} UTC / 期間: 直近 {period} / 銘柄数: {n_tickers}",
        f"- ブレイク日の終値で買い、{HOLD_DAYS} 営業日以内に先に +{TARGET_PCT:.0f}% なら利確、"
        f"先に -{STOP_PCT:.0f}% なら損切り、どちらも無ければ {HOLD_DAYS} 日後に手じまい",
        "- PF（プロフィットファクター）= 利益の合計 ÷ 損失の合計。1 を超えればプラス",
        "- 上場廃止銘柄を含まないため、成績は実際より良く出やすい。手数料・スリッページは含まない",
        "",
        "## ルール別の成績",
        "",
    ]
    rows = [dict({"ルール": "比較用: トレンドテンプレート通過日にランダムに買う"}, **stats(base))]
    rows += [dict({"ルール": name}, **stats(ev[m])) for name, m in rules(ev)]
    lines.append(to_md(rows))

    cur = dict(rules(ev))[next(k for k, _ in rules(ev) if k.startswith("★"))]
    sub = ev[cur].copy()
    if len(sub):
        sub["year"] = sub["date"].str[:4]
        lines += ["", "## 年別（★現在の基準）", ""]
        lines.append(to_md([dict({"年": y}, **stats(g)) for y, g in sub.groupby("year")]))
        lines += ["", "## ★現在の基準に該当したブレイク（新しい順・最大 30 件）", ""]
        show = sub.sort_values("date", ascending=False).head(30)
        lines.append(to_md([{
            "日付": r["date"], "銘柄": r["ticker"], "収縮(%)": r["depths"].replace("/", "→"),
            "ベース(週)": round(r["base_days"] / 5, 1), "出来高枯渇": f"{r['dryup']:.0%}",
            "ブレイク出来高": f"{r['vol_ratio']:.1f}倍", "結果": f"{r['result']:+.1f}%", "決着": r["exit"],
        } for _, r in show.iterrows()]))
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="VCP 判定の検証")
    ap.add_argument("--period", default="5y", help="株価の取得期間（yfinance の period。既定 5y）")
    ap.add_argument("--limit", type=int, default=None, help="銘柄数を絞る（試し用）")
    ap.add_argument("--cache", default=None, help="株価を保存・再利用するファイル")
    ap.add_argument("--out", default=REPORT_MD, help="レポートの出力先（Markdown）")
    args = ap.parse_args(argv)

    data = load_prices(args.period, args.limit, args.cache)
    if not data["close"]:
        log.error("株価を取得できませんでした")
        return 1
    log.info("トレンドテンプレートの判定中...")
    close = pd.DataFrame(data["close"]).astype("float32")
    volume = pd.DataFrame(data["volume"]).reindex(close.index).astype("float32")
    ok, rank = trend_template_mask(close, volume)
    del close, volume

    log.info("ブレイクを検出中...")
    ev = find_breakouts(data, ok, rank)
    log.info(f"ブレイク: {len(ev)} 件")
    base = baseline(data, ok)
    if ev.empty:
        log.error("ブレイクが 1 件も見つかりませんでした")
        return 1

    md = report(ev, base, data.get("period", args.period), len(data["close"]))
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(md)
    ev.to_csv(EVENTS_CSV if args.out == REPORT_MD else os.path.splitext(args.out)[0] + "_events.csv",
              index=False)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
