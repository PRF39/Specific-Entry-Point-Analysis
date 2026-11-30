#!/usr/bin/env python3
"""
Minervini Trend Template Screener
マーク・ミネルヴィニのトレンドテンプレートを用いた米国株スクリーニング
"""

import glob
import io
import os
import time
import logging
from datetime import datetime
from urllib.request import urlopen

import numpy as np
import pandas as pd
import yfinance as yf

import report_html as rh
import sector_data

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────
# 定数
# ─────────────────────────────────────────────────────────────

NASDAQ_LIST_URL = "ftp://ftp.nasdaqtrader.com/SymbolDirectory/nasdaqlisted.txt"
OTHER_LIST_URL  = "ftp://ftp.nasdaqtrader.com/symboldirectory/otherlisted.txt"

MIN_BARS   = 253   # C252 の計算に最低限必要なバー数
BATCH_SIZE = 100   # yfinance 一括取得のバッチサイズ


# ─────────────────────────────────────────────────────────────
# 1. ティッカー取得（Nasdaq FTP → HTTP）
# ─────────────────────────────────────────────────────────────

def _fetch_url(url: str) -> str:
    """HTTP/FTP から文字列を取得"""
    with urlopen(url, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def get_tickers() -> pd.DataFrame:
    """
    Nasdaq の銘柄リストを取得してフィルタリング。
    返り値: DataFrame['symbol', 'name']
    """
    sources = [
        (NASDAQ_LIST_URL, "Symbol"),
        (OTHER_LIST_URL,  "ACT Symbol"),
    ]

    frames = []
    for url, sym_col in sources:
        log.info(f"ティッカー取得中: {url}")
        raw = _fetch_url(url)
        df  = pd.read_csv(io.StringIO(raw), sep="|", dtype=str)

        # 末尾のファイル生成時刻行を除去
        df = df[df[sym_col].notna()]
        df = df[~df[sym_col].str.startswith("File Creation", na=True)]
        df = df[[sym_col, "Security Name"]].rename(
            columns={sym_col: "symbol", "Security Name": "name"}
        )
        frames.append(df)

    tickers = pd.concat(frames, ignore_index=True)

    # ① 記号（ハイフン・ドット等）を含まない → アルファベットのみ
    tickers = tickers[tickers["symbol"].str.match(r"^[A-Z]+$", na=False)]

    # ② 1〜5 文字
    tickers = tickers[tickers["symbol"].str.len().between(1, 5)]

    # ③ Security Name 条件
    include = r"Common Stock|Ordinary Shares|ADR"
    exclude = r"\bETF\b|\bETN\b|Fund|Warrant|Preferred"
    tickers = tickers[
        tickers["name"].str.contains(include, case=False, regex=True, na=False)
        & ~tickers["name"].str.contains(exclude, case=False, regex=True, na=False)
    ]

    tickers = tickers.drop_duplicates("symbol").reset_index(drop=True)
    log.info(f"フィルタリング後の銘柄数: {len(tickers)}")
    return tickers


# ─────────────────────────────────────────────────────────────
# 2. 株価一括取得
# ─────────────────────────────────────────────────────────────

def fetch_all_prices(symbols: list) -> dict:
    """
    全銘柄の終値(過去約2年分)をバッチ単位で取得。
    返り値: {symbol: pd.Series(close)}
    """
    all_close: dict[str, pd.Series] = {}
    total = len(symbols)

    for i in range(0, total, BATCH_SIZE):
        batch = symbols[i : i + BATCH_SIZE]
        log.info(f"  株価取得: {i + len(batch)}/{total} 銘柄完了")

        try:
            raw = yf.download(
                batch,
                period="2y",
                auto_adjust=True,
                progress=False,
                threads=True,
            )
            if raw.empty:
                continue

            if isinstance(raw.columns, pd.MultiIndex):
                # 複数ティッカー: ('Close', 'AAPL') 形式
                close_df = raw["Close"]
                for sym in batch:
                    if sym not in close_df.columns:
                        continue
                    s = close_df[sym].dropna()
                    if len(s) >= MIN_BARS:
                        all_close[sym] = s
            else:
                # 単一ティッカー
                s = raw["Close"].dropna()
                if len(s) >= MIN_BARS:
                    all_close[batch[0]] = s

        except Exception as exc:
            log.warning(f"バッチ取得エラー (offset={i}): {exc}")

        time.sleep(0.5)  # レート制限対策

    log.info(f"株価取得完了: {len(all_close)}/{total} 銘柄")
    return all_close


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
# 5. HTML レポート生成（カード + ミニチャート / 表）
# ─────────────────────────────────────────────────────────────

def previous_tickers(date_str: str, results_dir: str = "results") -> set | None:
    """date_str より前の直近のスクリーニング結果の銘柄集合（NEW 判定用）。無ければ None"""
    files = sorted(glob.glob(os.path.join(results_dir, "screening_[0-9]*.csv")))
    files = [f for f in files if os.path.basename(f)[10:18] < date_str]
    if not files:
        return None
    try:
        return set(pd.read_csv(files[-1], usecols=["Ticker"])["Ticker"].astype(str))
    except Exception as exc:
        log.warning(f"前回結果を読めません ({files[-1]}): {exc}")
        return None


def generate_html(df: pd.DataFrame, run_dt: str, close_map: dict | None = None,
                  prev: set | None = None, mkt_date: str = "") -> str:
    """
    GitHub Pages 用のダークテーマ HTML。
    カード表示（ミニチャート付き）と表表示を切り替えられる。
    """
    close_map = close_map or {}
    count  = len(df)
    rs90   = int((df["RS_Rank"] >= 90).sum()) if count else 0
    near5  = int((df["Pct_From_52W_High"] >= -5).sum()) if count else 0

    rows = []
    for _, r in df.iterrows():
        t = str(r["Ticker"])
        close = close_map.get(t)
        rows.append({
            "t":  t,
            "n":  rh.clean_company(r.get("Company", "")),
            "s":  r.get("Sector") if isinstance(r.get("Sector"), str) else rh.UNKNOWN,
            "i":  r.get("Industry") if isinstance(r.get("Industry"), str) else "",
            "p":  rh._num(r["Price"]),
            "d":  rh.day_change(close),
            "rs": rh._num(r["RS_Rank"], 1),
            "h":  rh._num(r["Pct_From_52W_High"], 1),
            "new": bool(prev is not None and t not in prev),
            "ch": rh.chart_payload(close),
        })

    kpis = [(count, "通過銘柄", rh.delta_html(count, len(prev)) if prev is not None else "")]
    if prev is not None:
        kpis.append((sum(1 for x in rows if x["new"]), "新規通過（前回比）"))
    kpis += [
        (rs90,  "RS 90以上"),
        (near5, "高値から5%以内"),
    ]

    cfg = {
        "cols": [
            {"k": "t",  "label": "Ticker",   "type": "ticker"},
            {"k": "n",  "label": "会社名",   "type": "name", "hm": True},
            {"k": "s",  "label": "セクター", "type": "sector", "hm": True},
            {"k": "p",  "label": "株価",     "type": "price", "num": True},
            {"k": "d",  "label": "前日比",   "type": "chg",   "num": True},
            {"k": "rs", "label": "RSランク", "short": "RS", "type": "rs", "num": True},
            {"k": "h",  "label": "高値比",   "type": "high",  "num": True},
        ],
        "card":  ["rs", "h"],
        "sorts": [
            ["rs", "RSランク順", "desc"], ["h", "高値に近い順", "desc"],
            ["d", "前日比 上昇順", "desc"], ["d", "前日比 下落順", "asc"],
            ["p", "株価 高い順", "desc"], ["t", "ティッカー順", "asc"],
        ],
        "sort": "rs", "dir": "desc",
        "filters": [
            {"id": "rs90", "k": "rs",  "min": 90, "label": "RS 90以上"},
            {"id": "h5",   "k": "h",   "min": -5, "label": "高値から5%以内"},
            {"id": "p10",  "k": "p",   "min": 10, "label": "株価 $10以上"},
        ] + ([{"id": "new", "k": "new", "flag": True, "label": "NEWのみ"}] if prev is not None else []),
    }

    return rh.render_page(
        page="index.html",
        title="Minervini Trend Template Screener",
        run_dt=run_dt,
        mkt_date=mkt_date,
        kpis=kpis,
        rows=rows,
        cfg=cfg,
        list_title="トレンドテンプレート通過銘柄",
        list_note="8条件すべてを満たす銘柄（RSランク80以上）",
        footer="Minervini Trend Template Screener — 自動生成レポート",
    )


# ─────────────────────────────────────────────────────────────
# main
# ─────────────────────────────────────────────────────────────

def main():
    run_dt   = rh.now_jst()
    date_str = datetime.utcnow().strftime("%Y%m%d")

    # ── 1. ティッカー取得 ────────────────────────────────────
    tickers_df = get_tickers()
    name_map   = dict(zip(tickers_df["symbol"], tickers_df["name"]))
    symbols    = tickers_df["symbol"].tolist()

    # ── 2. 株価一括取得 ──────────────────────────────────────
    log.info(f"株価データ取得開始 ({len(symbols)} 銘柄)...")
    close_map = fetch_all_prices(symbols)

    # ── 3. RS ランク算出 ─────────────────────────────────────
    log.info("RSランクを計算中...")
    rs_ranks = compute_rs_ranks(close_map)
    log.info(f"RSランク算出: {len(rs_ranks)} 銘柄")

    # ── 4. スクリーニング ────────────────────────────────────
    log.info("トレンドテンプレートでスクリーニング中...")
    results = []
    for sym, close in close_map.items():
        rs_rank = rs_ranks.get(sym)
        if rs_rank is None:
            continue
        row = screen_ticker(sym, close, rs_rank)
        if row:
            row["Company"] = name_map.get(sym, "")
            results.append(row)

    # ── セクター / 業種（キャッシュ共有: results/sector_cache.json）──
    if results:
        cache      = sector_data.load_cache()
        sector_map = sector_data.fetch_sectors([r["Ticker"] for r in results], cache)
        sector_data.save_cache(cache)
        for r in results:
            r["Sector"], r["Industry"] = sector_map[r["Ticker"]]

    # ── 結果 DataFrame 整形 ──────────────────────────────────
    # 既存列の並びは変えず、Sector / Industry は末尾に追加（CSV 利用側の互換性維持）
    cols = [
        "Ticker", "Company", "Price", "RS_Rank",
        "Pct_From_52W_High", "MA50", "MA150", "MA200",
        "52W_High", "52W_Low", "Sector", "Industry",
    ]
    df = (
        pd.DataFrame(results, columns=cols)
        .sort_values("RS_Rank", ascending=False)
        .reset_index(drop=True)
        if results
        else pd.DataFrame(columns=cols)
    )
    log.info(f"スクリーニング通過銘柄数: {len(df)}")

    # ── 5. ファイル出力 ──────────────────────────────────────
    os.makedirs("results", exist_ok=True)
    os.makedirs("docs",    exist_ok=True)

    # 前回の通過銘柄（NEW バッジ用）は今回の CSV を書く前に読む
    prev = previous_tickers(date_str)

    # CSV（日付付き + 最新版）
    csv_path = f"results/screening_{date_str}.csv"
    df.to_csv(csv_path,            index=False)
    df.to_csv("results/latest.csv", index=False)
    log.info(f"CSV 保存: {csv_path}")

    # HTML（GitHub Pages でスマホ表示）
    html = generate_html(df, run_dt, close_map=close_map, prev=prev,
                         mkt_date=rh.market_date(close_map))
    with open("docs/index.html", "w", encoding="utf-8") as fh:
        fh.write(html)
    log.info("HTML レポート保存: docs/index.html")

    return df


if __name__ == "__main__":
    main()
