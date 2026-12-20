#!/usr/bin/env python3
"""
銘柄リストと株価の取得（screening.py / new_highs_sector.py 共通）

全米株の株価（2年分の終値・高値・安値・出来高）を 1 回だけ取得し、両方の分析で使い回す。
以前は 2 つのスクリプトがそれぞれ全銘柄をダウンロードしていた。
"""

import io
import logging
import time
from dataclasses import dataclass, field
from urllib.request import urlopen

import pandas as pd
import yfinance as yf

import sector_data

log = logging.getLogger(__name__)

NASDAQ_LIST_URL = "ftp://ftp.nasdaqtrader.com/SymbolDirectory/nasdaqlisted.txt"
OTHER_LIST_URL  = "ftp://ftp.nasdaqtrader.com/symboldirectory/otherlisted.txt"

PERIOD     = "2y"   # RS 計算（252 営業日前）と 200 日線のチャート表示に必要
MIN_BARS   = 200    # これ未満の銘柄は捨てる（各分析側でさらに厳しい条件を見る）
BATCH_SIZE = 100

# SPAC（特別買収目的会社）は対象外にする。信託金で株価がほぼ動かず（毎日わずかに上がるだけ）、
# 強さと無関係に 52 週新高値が大量に出て、新高値の数・セクター集計・地合いの判定をゆがめるため。
# 「〜 Acquisition Corp.」などの社名か、業種のキャッシュが Shell Companies の銘柄を SPAC とみなす
SPAC_NAME     = r"\bAcquisitions?\b.*\b(?:Corp|Corporation|Inc|Co|Company|Ltd|Limited|Holdings)\b"
SPAC_INDUSTRY = "Shell Companies"

# 地合い表示に使う指数
INDEXES = {
    "^GSPC": "S&P500",
    "^IXIC": "NASDAQ総合",
    "^RUT":  "ラッセル2000",
}


@dataclass
class MarketData:
    tickers: pd.DataFrame                              # ['symbol', 'name']
    close:   dict = field(default_factory=dict)        # {symbol: Series}
    volume:  dict = field(default_factory=dict)        # {symbol: Series}
    high:    dict = field(default_factory=dict)        # {symbol: Series}（VCP 判定用、日中の高値）
    low:     dict = field(default_factory=dict)        # {symbol: Series}（同、日中の安値）
    index_close: dict = field(default_factory=dict)    # {"^GSPC": Series, ...}
    index_bars: dict = field(default_factory=dict)     # {"^GSPC": DataFrame(Close, Low, Volume)}（FTD の判定用、10 年分）
    spacs:   set  = field(default_factory=set)         # 除外した SPAC（過去の CSV からも除くため）
    usdjpy:  float | None = None                       # ドル円（株数の計算で円の資金をドルに直す）

    @property
    def names(self) -> dict:
        return dict(zip(self.tickers["symbol"], self.tickers["name"]))


# ────────────────────────────────────────────────────────────
# 銘柄リスト（Nasdaq FTP）
# ────────────────────────────────────────────────────────────

def _fetch_url(url: str) -> str:
    with urlopen(url, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def get_tickers() -> pd.DataFrame:
    """Nasdaq の銘柄リストを取得してフィルタリング。返り値: DataFrame['symbol', 'name']"""
    frames = []
    for url, sym_col in ((NASDAQ_LIST_URL, "Symbol"), (OTHER_LIST_URL, "ACT Symbol")):
        log.info(f"ティッカー取得中: {url}")
        df = pd.read_csv(io.StringIO(_fetch_url(url)), sep="|", dtype=str)
        df = df[df[sym_col].notna()]
        df = df[~df[sym_col].str.startswith("File Creation", na=True)]   # 末尾の生成時刻行
        frames.append(df[[sym_col, "Security Name"]].rename(
            columns={sym_col: "symbol", "Security Name": "name"}))

    tickers = pd.concat(frames, ignore_index=True)
    tickers = tickers[tickers["symbol"].str.match(r"^[A-Z]+$", na=False)]    # 記号を含まない
    tickers = tickers[tickers["symbol"].str.len().between(1, 5)]              # 1〜5 文字
    include = r"Common Stock|Ordinary Shares|ADR"
    exclude = r"\bETF\b|\bETN\b|Fund|Warrant|Preferred"
    tickers = tickers[
        tickers["name"].str.contains(include, case=False, regex=True, na=False)
        & ~tickers["name"].str.contains(exclude, case=False, regex=True, na=False)
    ]
    tickers = tickers.drop_duplicates("symbol").reset_index(drop=True)
    log.info(f"フィルタリング後の銘柄数: {len(tickers)}")
    return tickers


def spac_symbols(tickers: pd.DataFrame, cache: dict | None = None) -> set:
    """SPAC とみなす銘柄（社名 または 業種キャッシュの Shell Companies）"""
    by_name = tickers.loc[tickers["name"].str.contains(SPAC_NAME, case=False, regex=True, na=False), "symbol"]
    cache = sector_data.load_cache() if cache is None else cache
    by_industry = {t for t, e in cache.items() if e.get("industry") == SPAC_INDUSTRY}
    return set(by_name) | by_industry


# ────────────────────────────────────────────────────────────
# 株価（終値・高値・安値・出来高）
# ────────────────────────────────────────────────────────────

def fetch_prices(symbols: list, min_bars: int = MIN_BARS) -> tuple[dict, dict, dict, dict]:
    """
    全銘柄の株価をバッチ取得。
    返り値: ({symbol: close}, {symbol: volume}, {symbol: high}, {symbol: low})
    高値・安値は終値と同じ日付にそろえ、欠けている日は終値で埋める。
    最後の日の日足が「出来高だけあって価格が空欄」（Yahoo の確定待ち。日本時間の朝に起きる）の銘柄は、
    1 時間足から終値（最後の値）・高値・安値を補う（fill_last_close）。
    """
    closes: dict[str, pd.Series] = {}
    volumes: dict[str, pd.Series] = {}
    highs: dict[str, pd.Series] = {}
    lows: dict[str, pd.Series] = {}
    pending: dict[str, tuple] = {}   # 最後の日の価格が空欄の銘柄: {symbol: (日付, 出来高)}
    total = len(symbols)

    for i in range(0, total, BATCH_SIZE):
        batch = symbols[i : i + BATCH_SIZE]
        log.info(f"  株価取得: {i + len(batch)}/{total} 銘柄完了")
        try:
            raw = yf.download(batch, period=PERIOD, auto_adjust=True,
                              progress=False, threads=True)
            if raw.empty:
                continue
            multi = isinstance(raw.columns, pd.MultiIndex)
            for sym in batch:
                if multi:
                    if sym not in raw["Close"].columns:
                        continue
                    c, v = raw["Close"][sym], raw["Volume"][sym]
                    h, lo = raw["High"][sym], raw["Low"][sym]
                elif len(batch) == 1:
                    c, v, h, lo = raw["Close"], raw["Volume"], raw["High"], raw["Low"]
                else:
                    continue
                if len(c) and pd.isna(c.iloc[-1]) and pd.notna(v.iloc[-1]) and v.iloc[-1] > 0:
                    pending[sym] = (c.index[-1], float(v.iloc[-1]))
                c = c.dropna()
                if len(c) >= min_bars:
                    closes[sym] = c
                    volumes[sym] = v.reindex(c.index).fillna(0)
                    highs[sym] = h.reindex(c.index).fillna(c).astype("float32")
                    lows[sym] = lo.reindex(c.index).fillna(c).astype("float32")
        except Exception as exc:
            log.warning(f"バッチ取得エラー (offset={i}): {exc}")
        time.sleep(0.5)  # レート制限対策

    log.info(f"株価取得完了: {len(closes)}/{total} 銘柄")
    fill_last_close({s: x for s, x in pending.items() if s in closes}, closes, volumes, highs, lows)
    return closes, volumes, highs, lows


def _append(s: pd.Series, d, v) -> pd.Series:
    return pd.concat([s, pd.Series([v], index=pd.DatetimeIndex([d]), dtype=s.dtype)])


def fill_last_close(pending: dict, closes: dict, volumes: dict, highs: dict, lows: dict,
                    hourly: dict | None = None) -> int:
    """最後の日の価格が空欄の銘柄に、1 時間足から終値（その日の最後の値 = 引け直前）・高値・安値を足す。
    pending: {symbol: (日付, 出来高)}。hourly（{symbol: DataFrame[Close, High, Low]}）を渡すとダウンロードしない（テスト用）"""
    if not pending:
        return 0
    log.info(f"最後の日の終値が未確定の銘柄: {len(pending)} 件。1 時間足の最後の値で補います")
    syms, filled = list(pending), 0
    for i in range(0, len(syms), BATCH_SIZE):
        batch = syms[i : i + BATCH_SIZE]
        if hourly is None:
            try:
                raw = yf.download(batch, period="5d", interval="1h", auto_adjust=True,
                                  progress=False, threads=True)
            except Exception as exc:
                log.warning(f"1 時間足の取得エラー: {exc}")
                continue
            if raw.empty:
                continue
            multi = isinstance(raw.columns, pd.MultiIndex)
            series = {}
            for s in batch:
                if multi and s not in raw["Close"].columns:
                    continue
                series[s] = pd.DataFrame({k: (raw[k][s] if multi else raw[k]) for k in ("Close", "High", "Low")})
        else:
            series = {s: hourly[s] for s in batch if s in hourly}
        for sym in batch:
            hs = series.get(sym)
            if hs is None:
                continue
            hs = hs.dropna(subset=["Close"])
            d, vol = pending[sym]
            idx = hs.index.tz_convert("America/New_York") if hs.index.tz is not None else hs.index
            hs = hs[idx.date == pd.Timestamp(d).date()]
            if hs.empty:
                continue
            px = float(hs["Close"].iloc[-1])
            hi, low = float(hs["High"].max()), float(hs["Low"].min())
            if closes[sym].index[-1] >= pd.Timestamp(d):
                continue
            closes[sym] = _append(closes[sym], d, px)
            volumes[sym] = _append(volumes[sym], d, vol)
            highs[sym] = _append(highs[sym], d, max(hi, px))
            lows[sym] = _append(lows[sym], d, min(low, px))
            filled += 1
        if hourly is None:
            time.sleep(0.5)
    log.info(f"終値を補った銘柄: {filled}/{len(pending)}")
    return filled


def fetch_indexes() -> dict:
    """地合い表示用の指数の終値"""
    out = {}
    try:
        raw = yf.download(list(INDEXES), period=PERIOD, auto_adjust=True,
                          progress=False, threads=True)
        for sym in INDEXES:
            if sym in raw["Close"].columns:
                s = raw["Close"][sym].dropna()
                if len(s) >= MIN_BARS:
                    out[sym] = s
    except Exception as exc:
        log.warning(f"指数の取得に失敗しました: {exc}")
    return out


def fetch_index_bars(period: str = "10y") -> dict:
    """FTD・売り抜け日の判定用に S&P500・NASDAQ総合の終値・安値・出来高（調整の始まりからたどるので長めに取る）"""
    out = {}
    for sym in ("^GSPC", "^IXIC"):
        try:
            d = yf.Ticker(sym).history(period=period, auto_adjust=False)[["Close", "Low", "Volume"]]
            d.index = d.index.tz_localize(None).normalize()
            d = d.dropna()
            if len(d) >= MIN_BARS:
                out[sym] = d
        except Exception as exc:
            log.warning(f"指数の出来高の取得に失敗しました（{sym}）: {exc}")
    return out


def fetch_usdjpy() -> float | None:
    """ドル円の直近値（取得できなければ None）"""
    try:
        s = yf.download("JPY=X", period="5d", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
        return round(float(s.iloc[-1]), 2) if len(s) else None
    except Exception as exc:
        log.warning(f"ドル円の取得に失敗しました: {exc}")
        return None


def load() -> MarketData:
    """銘柄リスト + 全銘柄の株価 + 指数をまとめて取得"""
    tickers = get_tickers()
    spacs = spac_symbols(tickers)
    is_spac = tickers["symbol"].isin(spacs)
    log.info(f"SPAC を除外: {int(is_spac.sum())} 銘柄")
    tickers = tickers[~is_spac].reset_index(drop=True)
    log.info(f"株価データ取得開始 ({len(tickers)} 銘柄)...")
    close, volume, high, low = fetch_prices(tickers["symbol"].tolist())
    return MarketData(tickers=tickers, close=close, volume=volume, high=high, low=low,
                      index_close=fetch_indexes(), index_bars=fetch_index_bars(), spacs=spacs, usdjpy=fetch_usdjpy())
