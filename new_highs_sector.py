#!/usr/bin/env python3
"""
52週新高値セクター分析スクリプト
強気相場の初期にリーダーとなるセクター・業種を特定する
"""

import glob
import html
import os
import sys
import logging
from collections import Counter
from datetime import datetime

import pandas as pd

import market_data
import market_env
import report_html as rh
import sector_data
from labels_ja import industry_ja, sector_ja

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ────────────────────────────────────────────────────────────
# 定数
# ────────────────────────────────────────────────────────────
AT_HIGH_PCT     = -1.0   # 「新高値」閾値（52週高値の1%以内）
NEAR_HIGH_PCT   = -5.0   # 「高値近接」閾値（52週高値の5%以内）
HISTORY_DAYS    = 90     # 推移グラフに使う日数（日付付き CSV は 90 日で自動削除される）
TREND_LOOKBACK  = 5      # ランキングの「5日前比」
INDUSTRY_TOP    = 15     # 業種ランキングで最初に表示する件数
LEADER_TOP      = 10     # 業種ランキングでこの順位以内を「リーダー業種」とする（トレンドテンプレート側と共通）
# 業種ランキングから外す業種。SPAC は信託金で株価がほぼ動かず、強さと無関係に「新高値」が大量に出る
# （SPAC は market_data で銘柄リストから除外済み。社名で見分けられなかったものへの念のための除外）
EXCLUDE_INDUSTRIES = {market_data.SPAC_INDUSTRY}

AGG_COLUMNS = ["AT_High_Count", "Near_High_Count", "Avg_Pct_From_High", "Top_Tickers"]


# ────────────────────────────────────────────────────────────
# 1〜2. ティッカー・株価の取得 → market_data.py（screening.py と共通、1 回だけ取得）
# ────────────────────────────────────────────────────────────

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
# 5. セクター / 業種別の集計
# ────────────────────────────────────────────────────────────

# ランキング表の 2 列目に出す上位の分類（業種 → セクター、テーマ → 業種）
PARENT = {"Industry": "Sector", "Theme": "Industry"}


def aggregate_groups(stocks_df: pd.DataFrame, col: str) -> pd.DataFrame:
    """col（Sector / Industry / Theme）ごとの新高値数・高値近接数など"""
    extra = [PARENT[col]] if col in PARENT else []
    if stocks_df.empty or col not in stocks_df.columns:
        return pd.DataFrame(columns=[col] + extra + AGG_COLUMNS)

    rows = []
    for name, grp in stocks_df.groupby(col):
        if not isinstance(name, str) or not name:
            continue
        row = {col: name}
        for p in extra:
            row[p] = Counter(grp[p]).most_common(1)[0][0]
        row.update({
            "AT_High_Count":     int((grp["Pct_From_52W_High"] >= AT_HIGH_PCT).sum()),
            "Near_High_Count":   len(grp),
            "Avg_Pct_From_High": round(grp["Pct_From_52W_High"].mean(), 1),
            "Top_Tickers":       ", ".join(
                grp.sort_values("Pct_From_52W_High", ascending=False).head(5)["Ticker"]),
        })
        rows.append(row)

    if not rows:
        return pd.DataFrame(columns=[col] + extra + AGG_COLUMNS)
    return (
        pd.DataFrame(rows)
        .sort_values(["AT_High_Count", "Near_High_Count"], ascending=False)
        .reset_index(drop=True)
    )


def aggregate_sectors(stocks_df: pd.DataFrame) -> pd.DataFrame:
    return aggregate_groups(stocks_df, "Sector")


def aggregate_industries(stocks_df: pd.DataFrame) -> pd.DataFrame:
    return aggregate_groups(stocks_df, "Industry")


def aggregate_themes(stocks_df: pd.DataFrame) -> pd.DataFrame:
    return aggregate_groups(stocks_df, "Theme")


def group_ranks(df: pd.DataFrame | None, col: str) -> dict:
    """ランキングの順位 {分類名: 順位}。ページのランキング表と同じ順（未取得・SPAC・テーマなしは除く）"""
    if df is None or df.empty or col not in df.columns:
        return {}
    names = [x for x in df[col] if _ranked(x, col)]
    return {name: rank for rank, name in enumerate(names, start=1)}


def industry_ranks(industry_df: pd.DataFrame | None) -> dict:
    """業種ランキングの順位 {業種（英語）: 順位}"""
    return group_ranks(industry_df, "Industry")


def theme_ranks(theme_df: pd.DataFrame | None) -> dict:
    """テーマ別ランキングの順位 {テーマ: 順位}"""
    return group_ranks(theme_df, "Theme")


def _ranked(name, col: str) -> bool:
    """ランキングで順位を付ける分類か（未取得・テーマなしと、業種の SPAC は除く）"""
    if not isinstance(name, str) or not name or name == sector_data.UNKNOWN:
        return False
    return not (col == "Industry" and name in EXCLUDE_INDUSTRIES)


# ────────────────────────────────────────────────────────────
# 5b. 新高値数の推移（日付付き CSV から再集計）
# ────────────────────────────────────────────────────────────

def load_history(today_str: str, today_df: pd.DataFrame | None = None,
                 results_dir: str = "results", days: int = HISTORY_DAYS,
                 exclude: set | None = None) -> list:
    """
    results/new_highs_stocks_YYYYMMDD.csv を古い順に読み、今日の分（メモリ上）を末尾に足す。
    休場日などで前回と銘柄・株価が完全に同じ日は除く。戻り値: [(YYYYMMDD, DataFrame), ...]
    exclude の銘柄（SPAC）は過去の CSV からも除き、推移グラフを今日の集計とそろえる。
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
    if exclude:
        items = [(d, df[~df["Ticker"].astype(str).isin(exclude)]) if "Ticker" in df.columns else (d, df)
                 for d, df in items]

    out, prev_key = [], None
    for d, df in items:
        if not {"Ticker", "Pct_From_52W_High"} <= set(df.columns):
            continue
        prices = df["Price"] if "Price" in df.columns else [None] * len(df)
        key = tuple(sorted(zip(df["Ticker"].astype(str), prices)))
        if key == prev_key:
            continue
        prev_key = key
        out.append((d, df))
    return out[-days:]


def group_history(history: list, lookup: dict, col: str, label) -> dict | None:
    """
    日ごとのグループ（セクター / 業種）別 新高値（1%以内）銘柄数。
    過去 CSV の分類は取得失敗で Unknown が多いため、現在のキャッシュ（lookup）で付け直す。
    戻り値: {"dates", "total", "known", "groups": [[表示名, [日ごとの数]], ...]}
    """
    if len(history) < 2:
        return None

    unknown = sector_data.UNKNOWN
    dates, total, known_ratio, daily = [], [], [], []
    for d, df in history:
        at = df[df["Pct_From_52W_High"] >= AT_HIGH_PCT]
        old = at[col] if col in at.columns else pd.Series([None] * len(at), index=at.index)
        counts: dict[str, int] = {}
        for t, s in zip(at["Ticker"].astype(str), old):
            g = lookup.get(t)
            if not g and isinstance(s, str) and s and s != unknown:
                g = s
            g = g or unknown
            counts[g] = counts.get(g, 0) + 1
        n = len(at)
        dates.append(d)
        total.append(n)
        known_ratio.append(round(1 - counts.get(unknown, 0) / n, 3) if n else 1.0)
        daily.append(counts)

    names = {g for c in daily for g in c} - {unknown}
    series = {g: [c.get(g, 0) for c in daily] for g in names}
    # 表示順: 直近の新高値数 → 期間合計
    order = sorted(series, key=lambda g: (-series[g][-1], -sum(series[g]), g))
    return {
        "dates":  dates,
        "total":  total,
        "known":  known_ratio,
        "groups": [[label(g), series[g]] for g in order],
    }


def sector_history(history: list, sector_lookup: dict) -> dict | None:
    """セクター別の推移（推移グラフ用に "sectors" キーで返す）"""
    h = group_history(history, sector_lookup, "Sector", sector_ja)
    if h:
        h["sectors"] = h.pop("groups")
    return h


def history_tickers(history: list) -> list:
    """履歴に登場する全銘柄（セクター未取得分の補完用）"""
    seen = {}
    for _, df in history:
        for t in df["Ticker"].astype(str):
            seen[t] = True
    return list(seen)


# ────────────────────────────────────────────────────────────
# 6. HTML 生成（地合い + セクター / 業種ランキング + 推移 + 銘柄カード/表）
# ────────────────────────────────────────────────────────────

def _deltas(groups: list | None, n_dates: int, lookback: int = TREND_LOOKBACK) -> dict:
    """{表示名: 新高値数の lookback 日前比}。履歴が足りなければ空"""
    if not groups or n_dates <= lookback:
        return {}
    return {g: v[-1] - v[-1 - lookback] for g, v in groups}


def _delta_cell(d) -> str:
    if d is None:
        return '<td class="r num mu">—</td>'
    cls = "up" if d > 0 else "dn" if d < 0 else "mu"
    txt = f"{d:+d}" if d else "±0"
    return f'<td class="r num {cls}">{txt}</td>'


COL_LABEL = {"Sector": "セクター", "Industry": "業種", "Theme": "テーマ"}


def _rank_table(df: pd.DataFrame, col: str, label, deltas: dict, attr: str,
                with_sector: bool = False, top: int | None = None) -> str:
    """ランキング表（セクター / 業種 / テーマ共通）。top を超える行は「すべて表示」で開く。
    with_sector: 2 列目に上位の分類（業種ならセクター、テーマなら業種）を出す"""
    known = df[df[col].map(lambda x: _ranked(x, col))] if not df.empty else df
    ncol = 6 + bool(deltas) + with_sector
    parent = PARENT.get(col, "Sector")
    parent_label = industry_ja if parent == "Industry" else sector_ja
    if known.empty:
        return f'<div class="wrap"><table><tbody><tr><td colspan="{ncol}" class="empty">データなし</td></tr></tbody></table></div>'

    max_at = max(int(known["AT_High_Count"].max()), 1)
    tid = f"rank-{attr}"
    parts = []
    for rank, (_, r) in enumerate(known.iterrows(), start=1):
        name  = html.escape(label(r[col]))
        width = int(r["AT_High_Count"] / max_at * 100)
        hidden = ' hidden' if top and rank > top else ''
        parts.append(
            f'<tr class="click" data-{attr}="{name}" title="クリックで下の銘柄をこの分類に絞り込み"{hidden}>'
            f'<td class="rk num">{rank}</td>'
            f'<td class="sc">{name}</td>'
            + (f'<td class="sc mu hm">{html.escape(parent_label(r[parent]))}</td>' if with_sector else "")
            + f'<td class="r num"><div class="bar"><span class="t"><span class="f" style="width:{width}%"></span></span>'
            f'<b class="at">{int(r["AT_High_Count"])}</b></div></td>'
            + (_delta_cell(deltas.get(label(r[col]))) if deltas else "")
            + f'<td class="r num hm">{int(r["Near_High_Count"])}</td>'
            f'<td class="r num mu hm">{r["Avg_Pct_From_High"]:.1f}%</td>'
            f'<td class="tkl hm">{html.escape(str(r["Top_Tickers"]))}</td>'
            f'</tr>'
        )
    head = (
        '<th>順位</th><th>' + COL_LABEL[col] + '</th>'
        + (f'<th class="hm">{COL_LABEL[parent]}</th>' if with_sector else "")
        + '<th class="r">新高値</th>'
        + (f'<th class="r">{TREND_LOOKBACK}日前比</th>' if deltas else "")
        + '<th class="r hm">高値5%以内</th><th class="r hm">平均高値比</th><th class="hm">代表銘柄（上位5）</th>'
    )
    out = (f'<div class="wrap"><table id="{tid}"><thead><tr>{head}</tr></thead>'
           f'<tbody>{"".join(parts)}</tbody></table></div>')
    rest = len(known) - top if top else 0
    if rest > 0:
        out += (f'<button class="more" onclick="this.remove();'
                f'document.querySelectorAll(\'#{tid} tr[hidden]\').forEach(function(r){{r.hidden=false;}})">'
                f'すべての{COL_LABEL[col]}を表示（残り {rest}）</button>')
    return out


def _sector_table(sector_df: pd.DataFrame, hist: dict | None = None) -> tuple[str, int]:
    """セクターランキング表。Unknown（セクター未取得）は順位から除外する。戻り値: (html, 除外銘柄数)"""
    deltas = _deltas(hist and hist.get("sectors"), len(hist["dates"]) if hist else 0)
    unknown = (
        int(sector_df.loc[sector_df["Sector"] == sector_data.UNKNOWN, "Near_High_Count"].sum())
        if not sector_df.empty else 0
    )
    table = (
        '<h2>セクター別ランキング<span class="note">新高値（52週高値の1%以内）の銘柄数順 ・ 行をタップで下の銘柄を絞り込み</span></h2>'
        + _rank_table(sector_df, "Sector", sector_ja, deltas, "sec")
    )
    if unknown:
        table += (f'<p class="notice">※ セクター情報を取得できなかった {unknown} 銘柄はランキングから除外しています'
                  '（次回の実行時に再取得します）。</p>')
    return table, unknown


def _industry_table(industry_df: pd.DataFrame, ind_hist: dict | None = None) -> str:
    deltas = _deltas(ind_hist and ind_hist.get("groups"), len(ind_hist["dates"]) if ind_hist else 0)
    return (
        '<h2>業種別ランキング<span class="note">リーダーはセクターより細かい業種単位で現れやすい ・ '
        f'{LEADER_TOP}位以内を「強い業種」として一覧の絞り込みに使用 ・ '
        'SPAC（シェル企業）は除外 ・ 行をタップで下の銘柄を絞り込み</span></h2>'
        + _rank_table(industry_df, "Industry", industry_ja, deltas, "ind",
                      with_sector=True, top=INDUSTRY_TOP)
    )


def _theme_table(theme_df: pd.DataFrame) -> str:
    return (
        '<h2>テーマ別ランキング<span class="note">業種をさらに細かく分けたもの（例: インフラ・ソフトウェア → '
        'サイバーセキュリティ）・ 会社の事業説明のキーワードから自動で分類（地方銀行・SPAC を除くほぼ全業種）'
        ' ・ 行をタップで下の銘柄を絞り込み</span></h2>'
        + _rank_table(theme_df, "Theme", str, {}, "thm", with_sector=True, top=INDUSTRY_TOP)
    )


def generate_html(sector_df: pd.DataFrame, stocks_df: pd.DataFrame, run_dt: str,
                  close_map: dict | None = None, name_map: dict | None = None,
                  mkt_date: str = "", hist: dict | None = None,
                  industry_df: pd.DataFrame | None = None, ind_hist: dict | None = None,
                  market: str = "", badge: str = "", theme_df: pd.DataFrame | None = None) -> str:
    close_map = close_map or {}
    name_map  = name_map or {}
    total_near  = len(stocks_df)
    total_at    = int((stocks_df["Pct_From_52W_High"] >= AT_HIGH_PCT).sum()) if not stocks_df.empty else 0
    num_sectors = int((sector_df["Sector"] != sector_data.UNKNOWN).sum()) if not sector_df.empty else 0

    # セクター・業種・テーマのランキングはタブで切り替え（縦に 3 つ並ぶと長すぎるため）
    sec_html, _ = _sector_table(sector_df, hist)
    sections = rh.tabs_html("rank", [
        ("業種", _industry_table(industry_df, ind_hist) if industry_df is not None else ""),
        ("テーマ", _theme_table(theme_df) if theme_df is not None and not theme_df.empty else ""),
        ("セクター", sec_html),
    ])
    sections += rh.trend_section(hist, TREND_LOOKBACK)

    ranks = industry_ranks(industry_df)
    tranks = theme_ranks(theme_df)
    rows = []
    for _, r in stocks_df.iterrows():
        t = str(r["Ticker"])
        close = close_map.get(t)
        th = r.get("Theme") if isinstance(r.get("Theme"), str) else ""
        rows.append({
            "t":  t,
            "n":  rh.clean_company(name_map.get(t, "")),
            "s":  sector_ja(r.get("Sector")),
            "i":  industry_ja(r.get("Industry")),
            "ir": ranks.get(r.get("Industry")),
            "th": th or None,
            "tr": tranks.get(th),
            "p":  rh._num(r["Price"]),
            "d":  rh.day_change(close),
            "h":  rh._num(r["Pct_From_52W_High"], 1),
            "at": bool(r["Pct_From_52W_High"] >= AT_HIGH_PCT),
            "ch": rh.chart_payload(close),
        })

    cfg = {
        "cols": [
            {"k": "t", "label": "ティッカー", "type": "ticker"},
            {"k": "n", "label": "会社名",   "type": "name", "hm": True},
            {"k": "s", "label": "セクター", "type": "sector"},
            {"k": "ir", "label": "業種（順位）", "type": "industry", "num": True, "asc": True, "hm": True},
            {"k": "p", "label": "株価",     "type": "price", "num": True},
            {"k": "d", "label": "前日比",   "type": "chg",   "num": True},
            {"k": "h", "label": "高値比",   "type": "high",  "num": True},
        ],
        "card":  ["h"],
        "row":   [["h", "高値から", "76px"], ["ir", "業種の順位", "84px"], ["s", "セクター", "150px"]],
        "sorts": [
            ["h", "高値に近い順", "desc"], ["ir", "業種が強い順", "asc"], ["tr", "テーマが強い順", "asc"],
            ["d", "前日比 上昇順", "desc"],
            ["d", "前日比 下落順", "asc"], ["p", "株価 高い順", "desc"], ["t", "ティッカー順", "asc"],
        ],
        "sort": "h", "dir": "desc",
        "filters": [
            {"id": "at",  "k": "at", "flag": True, "label": "新高値（1%以内）", "main": True},
            {"id": "p10", "k": "p",  "min": 10,    "label": "株価 $10以上", "main": True},
        ],
        "lead": LEADER_TOP,
    }

    return rh.render_page(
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
        market=market,
        badge=badge,
        before_list=sections,
        list_title="高値近接銘柄",
        list_note="52週高値から5%以内",
        footer="52週新高値セクター分析 — 自動生成レポート",
    )


# ────────────────────────────────────────────────────────────
# main
# ────────────────────────────────────────────────────────────

def main(md=None, env: dict | None = None, date_str: str | None = None,
         refresh_cache: bool = False):
    """
    md（market_data.MarketData）/ env（market_env.compute の結果）を渡すと
    株価を取り直さずに使う（run_daily.py から呼ぶ場合）。単体で実行した場合は自分で取得する。
    """
    run_dt = rh.now_jst()
    if md is None:
        md = market_data.load()
    if env is None:
        env = market_env.compute(md)
    close_map, name_map = md.close, md.names
    mkt_date = rh.market_date(close_map)
    # ファイルの日付は米国市場の取引日（実行が日付をまたいでもずれない）
    date_str = date_str or (mkt_date.replace("-", "") or datetime.utcnow().strftime("%Y%m%d"))

    os.makedirs("results", exist_ok=True)
    os.makedirs("docs",    exist_ok=True)

    # 3. 52週高値圏の銘柄を特定
    log.info("52週高値圏の銘柄を特定中...")
    stocks_df = find_near_highs(close_map)

    if stocks_df.empty:
        log.warning("高値近接銘柄が見つかりませんでした")
        stocks_df["Sector"]   = pd.Series(dtype=str)
        stocks_df["Industry"] = pd.Series(dtype=str)
        stocks_df["Theme"]    = pd.Series(dtype=str)
    else:
        # 4. セクター情報取得（高値近接銘柄のみ。取得失敗はキャッシュせず次回再取得）
        sector_cache = {} if refresh_cache else sector_data.load_cache()
        near_tickers = stocks_df["Ticker"].tolist()
        # 推移グラフ用に、過去の新高値銘柄でセクター未取得のものも（取得枠の範囲で）補完する
        near_set     = set(near_tickers)
        past         = [t for t in history_tickers(load_history(date_str, exclude=md.spacs))
                        if t not in near_set]
        sector_map   = sector_data.fetch_sectors(near_tickers + past, sector_cache)
        sector_data.save_cache(sector_cache)
        stocks_df["Sector"]   = stocks_df["Ticker"].map(lambda t: sector_map[t][0])
        stocks_df["Industry"] = stocks_df["Ticker"].map(lambda t: sector_map[t][1])
        # 業種より細かいテーマ（事業説明のキーワードから。説明が未取得の銘柄は空欄）
        stocks_df["Theme"]    = stocks_df["Ticker"].map(lambda t: sector_data.theme_of(sector_cache.get(t)))
        # 社名で見分けられなかった SPAC（今回はじめて業種を取得したもの）もここで除く
        spac = stocks_df["Industry"] == market_data.SPAC_INDUSTRY
        if spac.any():
            log.info(f"業種が Shell Companies（SPAC）の {int(spac.sum())} 銘柄を除外")
            stocks_df = stocks_df[~spac].reset_index(drop=True)

    # 5. セクター / 業種の集計 + 推移
    log.info("セクター・業種別に集計中...")
    sector_df   = aggregate_sectors(stocks_df)
    industry_df = aggregate_industries(stocks_df)
    theme_df    = aggregate_themes(stocks_df)
    log.info(f"セクター数: {len(sector_df)} / 業種数: {len(industry_df)} / テーマ数: {len(theme_df)}"
             f"（テーマ判明 {int((stocks_df['Theme'] != '').sum())} 銘柄）")
    cache    = sector_data.load_cache()
    history  = load_history(date_str, stocks_df, exclude=md.spacs)
    hist     = sector_history(history, {t: e["sector"] for t, e in cache.items() if e.get("sector")})
    ind_hist = group_history(history, {t: e["industry"] for t, e in cache.items() if e.get("industry")},
                             "Industry", industry_ja)
    log.info(f"推移データ: {len(hist['dates']) if hist else 0} 日分")

    # 6. 出力
    for name, df in (("new_highs_sector", sector_df), ("new_highs_industry", industry_df),
                     ("new_highs_theme", theme_df), ("new_highs_stocks", stocks_df)):
        df.to_csv(f"results/{name}_{date_str}.csv", index=False)
        df.to_csv(f"results/{name}.csv", index=False)
    log.info("CSV 保存完了")

    page_html = generate_html(sector_df, stocks_df, run_dt, close_map=close_map,
                              name_map=name_map, mkt_date=mkt_date, hist=hist,
                              industry_df=industry_df, ind_hist=ind_hist,
                              market=rh.market_html(env, market_env.previous(env)),
                              badge=rh.market_badge(env), theme_df=theme_df)
    with open("docs/new_highs_sector.html", "w", encoding="utf-8") as fh:
        fh.write(page_html)
    log.info("HTML レポート保存: docs/new_highs_sector.html")

    return sector_df, industry_df, theme_df


if __name__ == "__main__":
    main(refresh_cache="--refresh-cache" in sys.argv)
