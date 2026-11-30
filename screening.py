#!/usr/bin/env python3
"""
Minervini Trend Template Screener
マーク・ミネルヴィニのトレンドテンプレートを用いた米国株スクリーニング
"""

import glob
import os
import logging
from datetime import datetime

import numpy as np
import pandas as pd

import market_data
import market_env
import report_html as rh
import sector_data
from labels_ja import industry_ja, sector_ja
from market_data import get_tickers  # noqa: F401  互換用（test_screening.py が import する）

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────
# 定数
# ─────────────────────────────────────────────────────────────

MIN_BARS       = 253        # C252 の計算に最低限必要なバー数

# 流動性フィルタ（ミネルヴィニは低位株・出来高の少ない銘柄を避ける）
MIN_PRICE      = 10.0       # 株価 $10 以上
MIN_AVG_VOLUME = 200_000    # 50日平均出来高 20 万株以上
VOLUME_DAYS    = 50


# 1〜2. ティッカー・株価の取得 → market_data.py（new_highs_sector.py と共通、1 回だけ取得）


# ─────────────────────────────────────────────────────────────
# 3. RS 計算とパーセンタイルランク
# ─────────────────────────────────────────────────────────────

def _calc_rs_score(close: pd.Series) -> float | None:
    """
    Minervini RS スコア計算式。
    C63 は「63営業日前の終値」= close.iloc[-64] (今日=iloc[-1] より63日遡る)
    """
    if len(close) < MIN_BARS:
        return None

    C    = close.iloc[-1]
    C63  = close.iloc[-64]    # 63 営業日前
    C126 = close.iloc[-127]   # 126 営業日前
    C189 = close.iloc[-190]   # 189 営業日前
    C252 = close.iloc[-253]   # 252 営業日前

    # ゼロ除算と負値を防ぐ
    if any(x <= 0 for x in (C63, C126, C189, C252)):
        return None

    return (
        (C - C63)  / C63  * 0.4
        + (C - C126) / C126 * 0.2
        + (C - C189) / C189 * 0.2
        + (C - C252) / C252 * 0.2
    ) * 100


def compute_rs_ranks(close_map: dict) -> dict:
    """
    全銘柄の RS スコアからパーセンタイルランクを算出。
    返り値: {symbol: rank(0〜100)} — 上位 1% が約 99
    """
    scores = {sym: _calc_rs_score(s) for sym, s in close_map.items()}
    scores = {k: v for k, v in scores.items() if v is not None}
    ranks  = pd.Series(scores).rank(pct=True) * 100
    return ranks.to_dict()


# ─────────────────────────────────────────────────────────────
# 4. トレンドテンプレート 8 条件スクリーニング
# ─────────────────────────────────────────────────────────────

def screen_ticker(symbol: str, close: pd.Series, rs_rank: float) -> dict | None:
    """
    8 条件をすべて満たす場合は結果 dict を返す。
    1 つでも失敗すれば None。
    """
    if len(close) < MIN_BARS:
        return None

    cur = float(close.iloc[-1])

    # 移動平均（単純移動平均）
    ma50   = float(close.rolling(50).mean().iloc[-1])
    ma150  = float(close.rolling(150).mean().iloc[-1])
    ma200s = close.rolling(200).mean()
    ma200  = float(ma200s.iloc[-1])
    # 20 営業日前の MA200 (今日=iloc[-1]、20日前=iloc[-21])
    ma200_20d_ago = float(ma200s.iloc[-21])

    # 52 週高値・安値（約 252 営業日）
    hi52 = float(close.iloc[-252:].max())
    lo52 = float(close.iloc[-252:].min())

    # ── 8 条件 ──────────────────────────────────────────────
    passed = (
        cur > ma150 and cur > ma200          # 1: 株価 > MA150, MA200
        and ma150 > ma200                    # 2: MA150 > MA200
        and ma200 > ma200_20d_ago            # 3: MA200 が 20 日前より上昇
        and ma50 > ma150 and ma50 > ma200    # 4: MA50 > MA150, MA200
        and cur > ma50                       # 5: 株価 > MA50
        and cur >= lo52 * 1.30               # 6: 52 週安値から +30% 以上
        and cur >= hi52 * 0.75               # 7: 52 週高値から -25% 以内
        and rs_rank >= 80                    # 8: RS ランク 80 以上
    )

    if not passed:
        return None

    pct_from_high = (cur - hi52) / hi52 * 100

    return {
        "Ticker":             symbol,
        "Price":              round(cur,   2),
        "RS_Rank":            round(rs_rank, 1),
        "MA50":               round(ma50,  2),
        "MA150":              round(ma150, 2),
        "MA200":              round(ma200, 2),
        "52W_High":           round(hi52,  2),
        "52W_Low":            round(lo52,  2),
        "Pct_From_52W_High":  round(pct_from_high, 1),
    }


# ─────────────────────────────────────────────────────────────
# 5. 流動性フィルタ・過去の通過履歴（新規 / 連続通過日数）
# ─────────────────────────────────────────────────────────────

def liquidity(close: pd.Series, volume: pd.Series | None) -> tuple[bool, float | None]:
    """流動性フィルタ。返り値: (合格か, 50日平均出来高)"""
    avg_vol = None
    if volume is not None and len(volume):
        avg_vol = float(volume.iloc[-VOLUME_DAYS:].mean())
    ok = float(close.iloc[-1]) >= MIN_PRICE and avg_vol is not None and avg_vol >= MIN_AVG_VOLUME
    return ok, avg_vol


def past_passes(date_str: str, results_dir: str = "results") -> list[set]:
    """
    date_str より前のスクリーニング結果の銘柄集合を新しい順に返す。
    休場日などで前回と銘柄・株価が完全に同じ結果は 1 日として数える。
    """
    files = sorted(glob.glob(os.path.join(results_dir, "screening_[0-9]*.csv")), reverse=True)
    out, prev_key = [], None
    for f in files:
        d = os.path.basename(f)[10:18]
        if not d.isdigit() or d >= date_str:
            continue
        try:
            df = pd.read_csv(f, usecols=lambda c: c in ("Ticker", "Price"))
        except Exception as exc:
            log.warning(f"過去の結果を読めません ({f}): {exc}")
            break   # 途中が欠けると連続日数を正しく数えられないので打ち切る
        prices = df["Price"] if "Price" in df.columns else [None] * len(df)
        key = tuple(sorted(zip(df["Ticker"].astype(str), prices)))
        if key == prev_key:
            continue
        prev_key = key
        out.append(set(df["Ticker"].astype(str)))
    return out


def pass_streak(ticker: str, past: list[set]) -> int:
    """今日を含めた連続通過日数"""
    n = 1
    for s in past:
        if ticker not in s:
            break
        n += 1
    return n


def previous_tickers(date_str: str, results_dir: str = "results") -> set | None:
    """直近の過去結果の銘柄集合（互換用）。無ければ None"""
    past = past_passes(date_str, results_dir)
    return past[0] if past else None


# ─────────────────────────────────────────────────────────────
# 6. HTML レポート生成（カード + ミニチャート / 表）
# ─────────────────────────────────────────────────────────────

def generate_html(df: pd.DataFrame, run_dt: str, close_map: dict | None = None,
                  prev: set | None = None, mkt_date: str = "",
                  past: list[set] | None = None, market: str = "") -> str:
    """
    GitHub Pages 用のダークテーマ HTML。
    カード表示（ミニチャート付き）と表表示を切り替えられる。
    past（過去の通過銘柄の集合、新しい順）を渡すと「新規」と連続通過日数を表示する。
    """
    close_map = close_map or {}
    if past is None and prev is not None:
        past = [prev]
    has_past = bool(past)
    prev = past[0] if has_past else None
    count = len(df)
    rs90  = int((df["RS_Rank"] >= 90).sum()) if count else 0
    near5 = int((df["Pct_From_52W_High"] >= -5).sum()) if count else 0

    rows = []
    for _, r in df.iterrows():
        t = str(r["Ticker"])
        close = close_map.get(t)
        rows.append({
            "t":   t,
            "n":   rh.clean_company(r.get("Company", "")),
            "s":   sector_ja(r.get("Sector")),
            "i":   industry_ja(r.get("Industry")),
            "p":   rh._num(r["Price"]),
            "d":   rh.day_change(close),
            "rs":  rh._num(r["RS_Rank"], 1),
            "h":   rh._num(r["Pct_From_52W_High"], 1),
            "sk":  pass_streak(t, past) if has_past else None,
            "new": bool(has_past and t not in prev),
            "ch":  rh.chart_payload(close),
        })

    kpis = [(count, "通過銘柄", rh.delta_html(count, len(prev)) if has_past else "")]
    if has_past:
        kpis.append((sum(1 for x in rows if x["new"]), "新規通過（前回比）"))
    kpis += [
        (rs90,  "RS 90以上"),
        (near5, "高値から5%以内"),
    ]

    cols = [
        {"k": "t",  "label": "ティッカー", "type": "ticker"},
        {"k": "n",  "label": "会社名",   "type": "name", "hm": True},
        {"k": "s",  "label": "セクター", "type": "sector", "hm": True},
        {"k": "p",  "label": "株価",     "type": "price", "num": True},
        {"k": "d",  "label": "前日比",   "type": "chg",   "num": True},
        {"k": "rs", "label": "RSランク", "short": "RS", "type": "rs", "num": True},
        {"k": "h",  "label": "高値比",   "type": "high",  "num": True},
    ]
    sorts = [
        ["rs", "RSランク順", "desc"], ["h", "高値に近い順", "desc"],
        ["d", "前日比 上昇順", "desc"], ["d", "前日比 下落順", "asc"],
        ["p", "株価 高い順", "desc"], ["t", "ティッカー順", "asc"],
    ]
    filters = [
        {"id": "rs90", "k": "rs", "min": 90, "label": "RS 90以上"},
        {"id": "h5",   "k": "h",  "min": -5, "label": "高値から5%以内"},
    ]
    if has_past:
        cols.insert(6, {"k": "sk", "label": "連続通過", "type": "streak", "num": True, "hm": True})
        sorts[2:2] = [["sk", "連続通過日数 長い順", "desc"], ["sk", "連続通過日数 短い順", "asc"]]
        filters.append({"id": "new", "k": "new", "flag": True, "label": "新規のみ"})

    cfg = {"cols": cols, "card": ["rs", "h"], "sorts": sorts, "sort": "rs", "dir": "desc",
           "filters": filters}

    return rh.render_page(
        page="index.html",
        title="ミネルヴィニ・トレンドテンプレート",
        run_dt=run_dt,
        mkt_date=mkt_date,
        kpis=kpis,
        rows=rows,
        cfg=cfg,
        market=market,
        list_title="トレンドテンプレート通過銘柄",
        list_note=(f"8条件すべてを満たす銘柄（RSランク80以上）・株価 ${MIN_PRICE:.0f} 以上かつ "
                   f"{VOLUME_DAYS}日平均出来高 {MIN_AVG_VOLUME // 10000} 万株以上"),
        footer="ミネルヴィニ（Mark Minervini）のトレンドテンプレートによる米国株スクリーニング — 自動生成レポート",
    )


# ─────────────────────────────────────────────────────────────
# main
# ─────────────────────────────────────────────────────────────

def main(md=None, env: dict | None = None, date_str: str | None = None):
    """
    md（market_data.MarketData）/ env（market_env.compute の結果）を渡すと
    株価を取り直さずに使う（run_daily.py から呼ぶ場合）。単体で実行した場合は自分で取得する。
    """
    run_dt = rh.now_jst()
    if md is None:
        md = market_data.load()
    if env is None:
        env = market_env.compute(md)
    close_map, volume_map, name_map = md.close, md.volume, md.names
    mkt_date = rh.market_date(close_map)
    # ファイルの日付は米国市場の取引日（実行が日付をまたいでもずれない）
    date_str = date_str or (mkt_date.replace("-", "") or datetime.utcnow().strftime("%Y%m%d"))

    # ── RS ランク算出（流動性に関係なく全銘柄の中で順位付け）──
    log.info("RSランクを計算中...")
    rs_ranks = compute_rs_ranks(close_map)
    log.info(f"RSランク算出: {len(rs_ranks)} 銘柄")

    # ── スクリーニング（8 条件 → 流動性フィルタ）──────────────
    log.info("トレンドテンプレートでスクリーニング中...")
    results, illiquid = [], 0
    for sym, close in close_map.items():
        rs_rank = rs_ranks.get(sym)
        if rs_rank is None:
            continue
        row = screen_ticker(sym, close, rs_rank)
        if not row:
            continue
        ok, avg_vol = liquidity(close, volume_map.get(sym))
        if not ok:
            illiquid += 1
            continue
        row["Company"] = name_map.get(sym, "")
        row["Avg_Volume_50"] = int(avg_vol)
        results.append(row)
    log.info(f"流動性フィルタで除外: {illiquid} 銘柄（株価 ${MIN_PRICE:.0f} 未満 または 出来高不足）")

    # ── セクター / 業種（キャッシュ共有: results/sector_cache.json）──
    if results:
        cache      = sector_data.load_cache()
        sector_map = sector_data.fetch_sectors([r["Ticker"] for r in results], cache)
        sector_data.save_cache(cache)
        for r in results:
            r["Sector"], r["Industry"] = sector_map[r["Ticker"]]

    # ── 結果 DataFrame 整形 ──────────────────────────────────
    # 既存列の並びは変えず、追加列は末尾に足す（CSV 利用側の互換性維持）
    cols = [
        "Ticker", "Company", "Price", "RS_Rank",
        "Pct_From_52W_High", "MA50", "MA150", "MA200",
        "52W_High", "52W_Low", "Sector", "Industry", "Avg_Volume_50",
    ]
    df = (
        pd.DataFrame(results, columns=cols)
        .sort_values("RS_Rank", ascending=False)
        .reset_index(drop=True)
        if results
        else pd.DataFrame(columns=cols)
    )
    log.info(f"スクリーニング通過銘柄数: {len(df)}")

    # ── ファイル出力 ─────────────────────────────────────────
    os.makedirs("results", exist_ok=True)
    os.makedirs("docs",    exist_ok=True)

    # 過去の通過履歴（新規・連続日数）は今回の CSV を書く前に読む
    past = past_passes(date_str)

    csv_path = f"results/screening_{date_str}.csv"
    df.to_csv(csv_path,            index=False)
    df.to_csv("results/latest.csv", index=False)
    log.info(f"CSV 保存: {csv_path}")

    html = generate_html(df, run_dt, close_map=close_map, mkt_date=mkt_date, past=past,
                         market=rh.market_html(env, market_env.previous(env)))
    with open("docs/index.html", "w", encoding="utf-8") as fh:
        fh.write(html)
    log.info("HTML レポート保存: docs/index.html")

    return df


if __name__ == "__main__":
    main()
