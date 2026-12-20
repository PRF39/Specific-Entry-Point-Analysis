#!/usr/bin/env python3
"""
FTD（フォロースルー日）・売り抜け日・ブレイクの継続 の検証（過去データでの答え合わせ）

ブレイク 1 件ずつの成績（backtest_vcp.py の一覧。ブレイクした日の終値で買い、-8% で損切り・+20% で利確・
60 営業日で手じまい）を、その日の終値までで分かる次の状態で分けて比べる。
  ① FTD が出て上昇確認中か（基準を変えた場合も）   ② FTD 後の売り抜け日の数
  ③ 5〜20 営業日前にブレイクした銘柄のうち、今もブレイクした日の終値より上にある割合
    python backtest_ftd.py --cache prices.pkl      # 株価のキャッシュは backtest_vcp.py と共通

ブレイクは同じ時期に固まって出るので、件数が多くても独立ではない。PF の幅は「月」を単位に
抽出し直した 90% の範囲。前半・後半の両方で同じ向きの差が出ているかも見る。
"""

import argparse
import logging
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

import backtest_vcp as bv
import ftd
import market_env

log = logging.getLogger(__name__)
REPORT_MD = "results/backtest_ftd.md"
BOOT = 1000


def fetch_index(period: str) -> dict:
    out = {}
    for s in ftd.INDEXES:
        d = yf.Ticker(s).history(period=period, auto_adjust=False)
        d.index = d.index.tz_localize(None).normalize()
        out[s] = d
    return out


def pf(r) -> float:
    r = np.asarray(r, "float64")
    loss = -r[r <= 0].sum()
    return float(r[r > 0].sum() / loss) if loss > 0 else float("nan")


def row(label: str, x: pd.DataFrame, mid: pd.Timestamp) -> str:
    if len(x) < 30:
        return f"| {label} | {len(x)} | — | — | — | — | — | — | — |"
    g = [a.to_numpy() for _, a in x.groupby(x["date"].dt.to_period("M"))["result"]]
    rng = np.random.default_rng(0)
    b = [pf(np.concatenate([g[k] for k in rng.integers(0, len(g), len(g))])) for _ in range(BOOT)]
    r = x["result"]
    return (f"| {label} | {len(x)} | {len(g)} | {(r > 0).mean():.0%} | {r.mean():+.2f}% | {pf(r):.2f} "
            f"| {np.nanquantile(b, .05):.2f}〜{np.nanquantile(b, .95):.2f} "
            f"| {pf(r[x['date'] < mid]):.2f} | {pf(r[x['date'] >= mid]):.2f} |")


HEAD = ["| 条件 | 件数 | 月数 | 勝率 | 平均損益 | PF | PF の 90% 範囲 | 前半 PF | 後半 PF |",
        "|---|---|---|---|---|---|---|---|---|"]


def day_table(ix: dict, rule: ftd.Rule) -> pd.DataFrame:
    """どちらかの指数で FTD が有効なら conf。since / dist は有効な指数のうち FTD が新しいほう"""
    st = {k: ftd.states(d, rule) for k, d in ix.items()}
    return pd.DataFrame([ftd.combine({k: s.loc[:d].iloc[-1] for k, s in st.items() if len(s.loc[:d])})
                         for d in st[ftd.INDEXES[0]].index], index=st[ftd.INDEXES[0]].index)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", default="10y")
    ap.add_argument("--cache", default=None)
    ap.add_argument("--events", default=bv.EVENTS_CSV, help="ブレイクの一覧（無ければ作る）")
    ap.add_argument("--out", default=REPORT_MD)
    a = ap.parse_args(argv)

    data = bv.load_prices(a.period, None, a.cache)
    close = pd.DataFrame(data["close"]).astype("float32")
    vol = pd.DataFrame(data["volume"]).reindex(close.index).astype("float32")
    high = pd.DataFrame(data["high"]).reindex(close.index).astype("float32")
    ok, rank = bv.trend_template_mask(close, vol)
    if os.path.exists(a.events):
        ev = pd.read_csv(a.events, parse_dates=["date"])
    else:
        ev = bv.find_breakouts(data, ok, rank)
        ev["date"] = pd.to_datetime(ev["date"])
    del data, vol, rank
    ft = ftd.follow_through(close, ftd.breakouts(close, high, ok))
    ft["cnt_up"] = ok.sum(axis=1) > ok.sum(axis=1).shift(10)
    ix = fetch_index("11y")

    ev = ev.merge(ft, left_on="date", right_index=True, how="left")
    mid = ev["date"].median()
    L = ["# FTD・売り抜け日・ブレイクの継続の検証", "",
         f"- 作成: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC / ブレイク {len(ev)} 件"
         f"（{ev['date'].min():%Y-%m-%d} 〜 {ev['date'].max():%Y-%m-%d}）/ 前半・後半の境目 {mid:%Y-%m-%d}",
         "- ブレイクした日の終値で買い、60 営業日以内に先に +20% なら利確、先に -8% なら損切り、どちらも無ければ 60 日後に手じまい",
         "- ブレイクは同じ時期に固まるため、PF の幅は月単位で抽出し直した 90% の範囲。上場廃止銘柄を含まず、手数料なし", "",
         "## ① FTD（基準を変えた場合）", "", *HEAD, row("ブレイクすべて", ev, mid)]
    for cor in (8, 10):
        for gain in (1.25, 1.5, 1.7):
            d = day_table(ix, ftd.Rule(gain=gain, correction=cor))
            e = ev.merge(d, left_on="date", right_index=True, how="left")
            c = e["conf"].fillna(False).astype(bool)
            nm = f"調整 {cor}%・FTD +{gain}%"
            L += [row(f"{nm}：有効", e[c], mid), row(f"{nm}：うち FTD から 25 日以内", e[c & (e["since"] <= 25)], mid),
                  row(f"{nm}：なし", e[~c], mid)]
    d = day_table(ix, ftd.Rule())
    e = ev.merge(d, left_on="date", right_index=True, how="left")
    c = e["conf"].fillna(False).astype(bool)
    L += ["", f"## ② 売り抜け日の数（調整 {ftd.CORRECTION:g}%・FTD +{ftd.FTD_GAIN:g}%）", "", *HEAD]
    for lo, hi in ((0, 2), (3, 4), (5, 99)):
        L.append(row(f"FTD 有効・売り抜け {lo}〜{hi if hi < 99 else ''} 日", e[c & e["dist"].between(lo, hi)], mid))
    for lo, hi in ((0, 1), (2, 3), (4, 99)):
        L.append(row(f"うち FTD から 25 日以内・売り抜け {lo}〜{hi if hi < 99 else ''} 日",
                     e[c & (e["since"] <= 25) & e["dist"].between(lo, hi)], mid))
    L += ["", "## ③ 5〜20 日前にブレイクした銘柄が、今もブレイクした日の終値より上にある割合", "", *HEAD]
    w = e[e["n"] >= 10]
    B = ((0, 40), (40, 50), (50, 60), (60, 101))
    for lo, hi in B:
        L.append(row(f"{lo}〜{min(hi, 100)}%", w[(w["up_pct"] >= lo) & (w["up_pct"] < hi)], mid))
    L.append(row("10 件未満（判定しない）", e[~(e["n"] >= 10)], mid))
    L += ["", "### 地合い・FTD・候補数と組み合わせた場合", "", *HEAD]
    good = w["up_pct"] >= 50
    wc = w["conf"].fillna(False).astype(bool)
    # 画面（market_env.steps）と同じ: FTD 有効・FTD から CONFIRM_DAYS 日以降・売り抜け日が DIST_WARN 日未満・③ が FOLLOW_OK % 以上
    all3 = (wc & (w["since"].fillna(10**6) >= market_env.CONFIRM_DAYS) & (w["dist"] < market_env.DIST_WARN)
            & (w["up_pct"] >= market_env.FOLLOW_OK))
    for nm, m in (("50%以上", good), ("50%未満", ~good),
                  ("S&P500 が上向きの 200 日線より上・50%以上", w["bull"] & good),
                  ("S&P500 が上向きの 200 日線より上・50%未満", w["bull"] & ~good),
                  ("それ以外の地合い・50%以上", ~w["bull"] & good), ("それ以外の地合い・50%未満", ~w["bull"] & ~good),
                  ("FTD 有効・50%以上", wc & good), ("FTD 有効・50%未満", wc & ~good),
                  ("FTD なし・50%以上", ~wc & good), ("FTD なし・50%未満", ~wc & ~good),
                  ("画面の ✓ が 3 つそろう", all3), ("✓ が 3 つそろわない", ~all3),
                  ("通過銘柄が 10 日前より増えている", w["cnt_up"]), ("通過銘柄が 10 日前より減っている", ~w["cnt_up"])):
        L.append(row(nm, w[m], mid))
    md = "\n".join(L) + "\n"
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
