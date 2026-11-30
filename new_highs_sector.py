#!/usr/bin/env python3
"""
52週新高値セクター分析スクリプト
強気相場の初期にリーダーとなるセクターを特定する
"""

import glob
import html
import io
import os
import sys
import time
import logging
from datetime import datetime
from urllib.request import urlopen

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

# ────────────────────────────────────────────────────────────
# 定数
# ────────────────────────────────────────────────────────────
NASDAQ_LIST_URL   = "ftp://ftp.nasdaqtrader.com/SymbolDirectory/nasdaqlisted.txt"
OTHER_LIST_URL    = "ftp://ftp.nasdaqtrader.com/symboldirectory/otherlisted.txt"

MIN_BARS          = 200    # 52週高値計算に必要な最小バー数
BATCH_SIZE        = 100    # yfinance バッチサイズ
AT_HIGH_PCT       = -1.0   # 「新高値」閾値（52週高値の1%以内）
NEAR_HIGH_PCT     = -5.0   # 「高値近接」閾値（52週高値の5%以内）
HISTORY_DAYS      = 90     # 推移グラフに使う日数（日付付き CSV は 90 日で自動削除される）
TREND_LOOKBACK    = 5      # ランキングの「5日前比」


# ────────────────────────────────────────────────────────────
# 1. ティッカー取得（screening.py と同じロジック）
# ────────────────────────────────────────────────────────────

def _fetch_url(url: str) -> str:
    with urlopen(url, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def get_tickers() -> pd.DataFrame:
    sources = [
        (NASDAQ_LIST_URL, "Symbol"),
        (OTHER_LIST_URL,  "ACT Symbol"),
    ]
    frames = []
    for url, sym_col in sources:
        log.info(f"ティッカー取得中: {url}")
        raw = _fetch_url(url)
        df  = pd.read_csv(io.StringIO(raw), sep="|", dtype=str)
        df  = df[df[sym_col].notna()]
        df  = df[~df[sym_col].str.startswith("File Creation", na=True)]
        df  = df[[sym_col, "Security Name"]].rename(
            columns={sym_col: "symbol", "Security Name": "name"}
        )
        frames.append(df)

    tickers = pd.concat(frames, ignore_index=True)
    tickers = tickers[tickers["symbol"].str.match(r"^[A-Z]+$", na=False)]
    tickers = tickers[tickers["symbol"].str.len().between(1, 5)]
    include = r"Common Stock|Ordinary Shares|ADR"
    exclude = r"\bETF\b|\bETN\b|Fund|Warrant|Preferred"
    tickers = tickers[
        tickers["name"].str.contains(include, case=False, regex=True, na=False)
        & ~tickers["name"].str.contains(exclude, case=False, regex=True, na=False)
    ]
    tickers = tickers.drop_duplicates("symbol").reset_index(drop=True)
    log.info(f"フィルタリング後の銘柄数: {len(tickers)}")
    return tickers


# ────────────────────────────────────────────────────────────
# 2. 株価データ取得（過去2年分。52週高値は直近252営業日、200日線はチャート用）
# ────────────────────────────────────────────────────────────

def fetch_prices(symbols: list) -> dict:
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
                close_df = raw["Close"]
                for sym in batch:
                    if sym not in close_df.columns:
                        continue
                    s = close_df[sym].dropna()
                    if len(s) >= MIN_BARS:
                        all_close[sym] = s
            else:
                s = raw["Close"].dropna()
                if len(s) >= MIN_BARS:
                    all_close[batch[0]] = s

        except Exception as exc:
            log.warning(f"バッチ取得エラー (offset={i}): {exc}")

        time.sleep(0.5)

    log.info(f"株価取得完了: {len(all_close)}/{total} 銘柄")
    return all_close


# ────────────────────────────────────────────────────────────
# 3. 52週高値圏の銘柄を特定
# ────────────────────────────────────────────────────────────

def find_near_highs(close_map: dict) -> pd.DataFrame:
    rows = []
    for sym, close in close_map.items():
        cur  = float(close.iloc[-1])
        hi52 = float(close.iloc[-252:].max())   # 52 週 ≒ 252 営業日
        if hi52 <= 0:
            continue
        pct = (cur - hi52) / hi52 * 100
        if pct >= NEAR_HIGH_PCT:
            rows.append({
                "Ticker":            sym,
                "Price":             round(cur,  2),
                "52W_High":          round(hi52, 2),
                "Pct_From_52W_High": round(pct,  1),
            })

    df = (
        pd.DataFrame(rows)
        .sort_values("Pct_From_52W_High", ascending=False)
        .reset_index(drop=True)
        if rows
        else pd.DataFrame(columns=["Ticker", "Price", "52W_High", "Pct_From_52W_High"])
    )
    at_count = int((df["Pct_From_52W_High"] >= AT_HIGH_PCT).sum()) if not df.empty else 0
    log.info(f"高値近接銘柄数 (5%以内): {len(df)}  うち新高値 (1%以内): {at_count}")
    return df


# ────────────────────────────────────────────────────────────
# 4. セクター情報取得 → sector_data.py（screening.py と共通キャッシュ）
# ────────────────────────────────────────────────────────────

# ────────────────────────────────────────────────────────────
# 5. セクター集計
# ────────────────────────────────────────────────────────────

def aggregate_sectors(stocks_df: pd.DataFrame) -> pd.DataFrame:
    if stocks_df.empty or "Sector" not in stocks_df.columns:
        return pd.DataFrame(columns=[
            "Sector", "AT_High_Count", "Near_High_Count",
            "Avg_Pct_From_High", "Top_Tickers",
        ])

    rows = []
    for sector, grp in stocks_df.groupby("Sector"):
        at_count   = int((grp["Pct_From_52W_High"] >= AT_HIGH_PCT).sum())
        near_count = len(grp)
        avg_pct    = round(grp["Pct_From_52W_High"].mean(), 1)
        top5       = (
            grp.sort_values("Pct_From_52W_High", ascending=False)
               .head(5)["Ticker"]
               .tolist()
        )
        rows.append({
            "Sector":            sector,
            "AT_High_Count":     at_count,
            "Near_High_Count":   near_count,
            "Avg_Pct_From_High": avg_pct,
            "Top_Tickers":       ", ".join(top5),
        })

    return (
        pd.DataFrame(rows)
        .sort_values(["AT_High_Count", "Near_High_Count"], ascending=False)
        .reset_index(drop=True)
    )


# ────────────────────────────────────────────────────────────
# 5b. セクター別 新高値数の推移（日付付き CSV から再集計）
# ────────────────────────────────────────────────────────────

def load_history(today_str: str, today_df: pd.DataFrame | None = None,
                 results_dir: str = "results", days: int = HISTORY_DAYS) -> list:
    """
    results/new_highs_stocks_YYYYMMDD.csv を古い順に読み、今日の分（メモリ上）を末尾に足す。
    休場日などで前回と銘柄・株価が完全に同じ日は除く。戻り値: [(YYYYMMDD, DataFrame), ...]
    """
    prefix = "new_highs_stocks_"
    items = []
    for f in sorted(glob.glob(os.path.join(results_dir, prefix + "[0-9]*.csv"))):
        d = os.path.basename(f)[len(prefix):-4]
        if len(d) != 8 or not d.isdigit() or d >= today_str:
            continue
        try:
            items.append((d, pd.read_csv(f)))
        except Exception as exc:
            log.warning(f"履歴 CSV を読めません ({f}): {exc}")
    if today_df is not None:
        items.append((today_str, today_df))

    out, prev_key = [], None
    for d, df in items:
        if not {"Ticker", "Pct_From_52W_High"} <= set(df.columns):
            continue
        key = tuple(sorted(zip(df["Ticker"].astype(str), df.get("Price", pd.Series(dtype=float)))))
        if key == prev_key:
            continue
        prev_key = key
        out.append((d, df))
    return out[-days:]


def sector_history(history: list, sector_lookup: dict) -> dict | None:
    """
    日ごとのセクター別 新高値（1%以内）銘柄数。
    過去 CSV の Sector 列は取得失敗で Unknown が多いため、現在のキャッシュで付け直す。
    """
    if len(history) < 2:
        return None

    dates, total, known_ratio, daily = [], [], [], []
    for d, df in history:
        at = df[df["Pct_From_52W_High"] >= AT_HIGH_PCT]
        old = at["Sector"] if "Sector" in at.columns else pd.Series([None] * len(at), index=at.index)
        counts: dict[str, int] = {}
        for t, s in zip(at["Ticker"].astype(str), old):
            sec = sector_lookup.get(t)
            if not sec and isinstance(s, str) and s != sector_data.UNKNOWN:
                sec = s
            sec = sec or sector_data.UNKNOWN
            counts[sec] = counts.get(sec, 0) + 1
        n = len(at)
        dates.append(d)
        total.append(n)
        known_ratio.append(round(1 - counts.get(sector_data.UNKNOWN, 0) / n, 3) if n else 1.0)
        daily.append(counts)

    names = {s for c in daily for s in c} - {sector_data.UNKNOWN}
    sectors = {s: [c.get(s, 0) for c in daily] for s in names}
    # 表示順: 直近の新高値数 → 期間合計
    order = sorted(sectors, key=lambda s: (-sectors[s][-1], -sum(sectors[s]), s))
    return {
        "dates":   dates,
        "total":   total,
        "known":   known_ratio,
        "sectors": [[s, sectors[s]] for s in order],
    }


def history_tickers(history: list) -> list:
    """履歴に登場する全銘柄（セクター未取得分の補完用）"""
    seen = {}
    for _, df in history:
        for t in df["Ticker"].astype(str):
            seen[t] = True
    return list(seen)


# ────────────────────────────────────────────────────────────
# 6. HTML 生成（セクターランキング + 銘柄カード/表）
# ────────────────────────────────────────────────────────────

def _sector_deltas(hist: dict | None, lookback: int = TREND_LOOKBACK) -> dict:
    """{セクター: 新高値数の lookback 日前比}。履歴が足りなければ空"""
    if not hist or len(hist["dates"]) <= lookback:
        return {}
    return {s: v[-1] - v[-1 - lookback] for s, v in hist["sectors"]}


def _delta_cell(d) -> str:
    if d is None:
        return '<td class="r num mu">—</td>'
    cls = "up" if d > 0 else "dn" if d < 0 else "mu"
    txt = f"{d:+d}" if d else "±0"
    return f'<td class="r num {cls}">{txt}</td>'


def _sector_table(sector_df: pd.DataFrame, hist: dict | None = None) -> tuple[str, int]:
    """セクターランキング表。Unknown（セクター未取得）は順位から除外する。戻り値: (html, 除外銘柄数)"""
    deltas = _sector_deltas(hist)
    known   = sector_df[sector_df["Sector"] != sector_data.UNKNOWN] if not sector_df.empty else sector_df
    unknown = (
        int(sector_df.loc[sector_df["Sector"] == sector_data.UNKNOWN, "Near_High_Count"].sum())
        if not sector_df.empty else 0
    )

    if known.empty:
        body = '<tr><td colspan="7" class="empty">データなし</td></tr>'
    else:
        max_at = max(int(known["AT_High_Count"].max()), 1)
        parts = []
        for rank, (_, r) in enumerate(known.iterrows(), start=1):
            sec   = html.escape(str(r["Sector"]))
            width = int(r["AT_High_Count"] / max_at * 100)
            parts.append(
                f'<tr class="click" data-sec="{sec}" title="クリックでこのセクターの銘柄に絞り込み">'
                f'<td class="rk num">{rank}</td>'
                f'<td class="sc">{sec}</td>'
                f'<td class="r num"><div class="bar"><span class="t"><span class="f" style="width:{width}%"></span></span>'
                f'<b class="at">{int(r["AT_High_Count"])}</b></div></td>'
                + (_delta_cell(deltas.get(r["Sector"])) if deltas else "")
                + f'<td class="r num hm">{int(r["Near_High_Count"])}</td>'
                f'<td class="r num mu hm">{r["Avg_Pct_From_High"]:.1f}%</td>'
                f'<td class="tkl hm">{html.escape(str(r["Top_Tickers"]))}</td>'
                f'</tr>'
            )
        body = "\n".join(parts)

    table = (
        '<h2>セクター別ランキング<span class="note">新高値（52週高値の1%以内）の銘柄数順 ・ 行をタップで下の銘柄を絞り込み</span></h2>'
        '<div class="wrap"><table><thead><tr>'
        '<th>#</th><th>セクター</th><th class="r">新高値</th>'
        + (f'<th class="r">{TREND_LOOKBACK}日前比</th>' if deltas else "")
        + '<th class="r hm">高値5%以内</th>'
        '<th class="r hm">平均高値比</th><th class="hm">代表銘柄（上位5）</th>'
        f'</tr></thead><tbody>{body}</tbody></table></div>'
    )
    if unknown:
        table += (f'<p class="notice">※ セクター情報を取得できなかった {unknown} 銘柄はランキングから除外しています'
                  '（次回の実行時に再取得します）。</p>')
    return table, unknown


def generate_html(sector_df: pd.DataFrame, stocks_df: pd.DataFrame, run_dt: str,
                  close_map: dict | None = None, name_map: dict | None = None,
                  mkt_date: str = "", hist: dict | None = None) -> str:
    close_map = close_map or {}
    name_map  = name_map or {}
    total_near  = len(stocks_df)
    total_at    = int((stocks_df["Pct_From_52W_High"] >= AT_HIGH_PCT).sum()) if not stocks_df.empty else 0
    num_sectors = int((sector_df["Sector"] != sector_data.UNKNOWN).sum()) if not sector_df.empty else 0

    sector_html, _ = _sector_table(sector_df, hist)
    sector_html += rh.trend_section(hist, TREND_LOOKBACK)

    rows = []
    for _, r in stocks_df.iterrows():
        t = str(r["Ticker"])
        close = close_map.get(t)
        rows.append({
            "t":  t,
            "n":  rh.clean_company(name_map.get(t, "")),
            "s":  r.get("Sector") if isinstance(r.get("Sector"), str) else sector_data.UNKNOWN,
            "i":  r.get("Industry") if isinstance(r.get("Industry"), str) else "",
            "p":  rh._num(r["Price"]),
            "d":  rh.day_change(close),
            "h":  rh._num(r["Pct_From_52W_High"], 1),
            "at": bool(r["Pct_From_52W_High"] >= AT_HIGH_PCT),
            "ch": rh.chart_payload(close),
        })

    cfg = {
        "cols": [
            {"k": "t", "label": "Ticker",   "type": "ticker"},
            {"k": "n", "label": "会社名",   "type": "name", "hm": True},
            {"k": "s", "label": "セクター", "type": "sector"},
            {"k": "p", "label": "株価",     "type": "price", "num": True},
            {"k": "d", "label": "前日比",   "type": "chg",   "num": True},
            {"k": "h", "label": "高値比",   "type": "high",  "num": True},
        ],
        "card":  ["h"],
        "sorts": [
            ["h", "高値に近い順", "desc"], ["d", "前日比 上昇順", "desc"],
            ["d", "前日比 下落順", "asc"], ["p", "株価 高い順", "desc"], ["t", "ティッカー順", "asc"],
        ],
        "sort": "h", "dir": "desc",
        "filters": [
            {"id": "at",  "k": "at", "flag": True, "label": "新高値（1%以内）のみ"},
            {"id": "p10", "k": "p",  "min": 10,    "label": "株価 $10以上"},
        ],
    }

    return rh.render_page(
        page="new_highs_sector.html",
        title="52週新高値セクター分析",
        run_dt=run_dt,
        mkt_date=mkt_date,
        kpis=[
            (total_at,    "新高値銘柄（1%以内）"),
            (total_near,  "高値近接銘柄（5%以内）"),
            (num_sectors, "対象セクター数"),
        ],
        rows=rows,
        cfg=cfg,
        before_list=sector_html,
        list_title="高値近接銘柄",
        list_note="52週高値から5%以内",
        footer="52週新高値セクター分析 — 自動生成レポート",
    )


# ────────────────────────────────────────────────────────────
# main
# ────────────────────────────────────────────────────────────

def main():
    refresh_cache = "--refresh-cache" in sys.argv
    run_dt   = rh.now_jst()
    date_str = datetime.utcnow().strftime("%Y%m%d")

    os.makedirs("results", exist_ok=True)
    os.makedirs("docs",    exist_ok=True)

    # 1. ティッカー取得
    tickers_df = get_tickers()
    symbols    = tickers_df["symbol"].tolist()
    name_map   = dict(zip(tickers_df["symbol"], tickers_df["name"]))

    # 2. 株価データ取得（2年分）
    log.info(f"株価データ取得開始 ({len(symbols)} 銘柄)...")
    close_map = fetch_prices(symbols)

    # 3. 52週高値圏の銘柄を特定
    log.info("52週高値圏の銘柄を特定中...")
    stocks_df = find_near_highs(close_map)

    if stocks_df.empty:
        log.warning("高値近接銘柄が見つかりませんでした")
        stocks_df["Sector"]   = pd.Series(dtype=str)
        stocks_df["Industry"] = pd.Series(dtype=str)
    else:
        # 4. セクター情報取得（高値近接銘柄のみ。取得失敗はキャッシュせず次回再取得）
        sector_cache = {} if refresh_cache else sector_data.load_cache()
        near_tickers = stocks_df["Ticker"].tolist()
        # 推移グラフ用に、過去の新高値銘柄でセクター未取得のものも（取得枠の範囲で）補完する
        near_set     = set(near_tickers)
        past         = [t for t in history_tickers(load_history(date_str)) if t not in near_set]
        sector_map   = sector_data.fetch_sectors(near_tickers + past, sector_cache)
        sector_data.save_cache(sector_cache)
        stocks_df["Sector"]   = stocks_df["Ticker"].map(lambda t: sector_map[t][0])
        stocks_df["Industry"] = stocks_df["Ticker"].map(lambda t: sector_map[t][1])

    # 5. セクター集計 + 推移
    log.info("セクター別に集計中...")
    sector_df = aggregate_sectors(stocks_df)
    log.info(f"セクター数: {len(sector_df)}")
    lookup = {t: e["sector"] for t, e in sector_data.load_cache().items() if e.get("sector")}
    hist   = sector_history(load_history(date_str, stocks_df), lookup)
    log.info(f"推移データ: {len(hist['dates']) if hist else 0} 日分")

    # 6. 出力
    sector_df.to_csv(f"results/new_highs_sector_{date_str}.csv", index=False)
    sector_df.to_csv("results/new_highs_sector.csv", index=False)
    stocks_df.to_csv(f"results/new_highs_stocks_{date_str}.csv", index=False)
    stocks_df.to_csv("results/new_highs_stocks.csv", index=False)
    log.info("CSV 保存完了")

    page_html = generate_html(sector_df, stocks_df, run_dt, close_map=close_map,
                              name_map=name_map, mkt_date=rh.market_date(close_map), hist=hist)
    with open("docs/new_highs_sector.html", "w", encoding="utf-8") as fh:
        fh.write(page_html)
    log.info("HTML レポート保存: docs/new_highs_sector.html")

    return sector_df


if __name__ == "__main__":
    main()
