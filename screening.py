#!/usr/bin/env python3
"""
Minervini Trend Template Screener
マーク・ミネルヴィニのトレンドテンプレートを用いた米国株スクリーニング
"""

import glob
import html
import os
import logging
from datetime import date, datetime

import numpy as np
import pandas as pd

import market_data
import market_env
import new_highs_sector
import earnings
import fundamentals
import picks
import report_html as rh
import sector_data
import vcp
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

# RS 線（株価 ÷ S&P500）の新高値
RS_LINE_BENCH  = "^GSPC"
RS_LINE_DAYS   = 252        # 52 週

# 流動性フィルタ（ミネルヴィニは低位株・出来高の少ない銘柄を避ける）
MIN_PRICE      = 10.0       # 株価 $10 以上
MIN_AVG_VOLUME = 200_000    # 50日平均出来高 20 万株以上
VOLUME_DAYS    = 50

# 業種の強さ（52週新高値ページの業種別ランキングの順位）
LEADER_TOP     = new_highs_sector.LEADER_TOP     # この順位以内を「リーダー業種」とする
EARNINGS_WARN_DAYS = rh.EARNINGS_WARN_DAYS   # 決算までこの日数以内なら警告（決算をまたいで新規に買わない）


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


# CSV に追加する VCP 判定の列（英語。表示は generate_html で日本語にする）
VCP_COLUMNS = ["VCP_Status", "Pivot", "Pivot_Pct", "Contractions", "Base_Weeks",
               "Dryup_Pct", "Breakout_Vol_Pct", "VCP_Checks", "Breakout_Days_Ago"]


def vcp_columns(close: pd.Series, high, low, volume) -> dict:
    """VCP 判定（vcp.py）の結果を CSV の列にする。判定できなければ空"""
    try:
        res = vcp.analyze(close, high, low, volume)
    except Exception as exc:   # 1 銘柄の判定失敗で全体を止めない
        log.warning(f"VCP 判定に失敗: {exc}")
        res = None
    if not res:
        return {c: None for c in VCP_COLUMNS}
    return {
        "VCP_Status":       vcp.STATUS_KEY[res["status"]],
        "Pivot":            res["pivot"],
        "Pivot_Pct":        res["pivot_pct"],
        "Contractions":     "/".join(f"{d:g}" for d in res["depths"]),
        "Base_Weeks":       res["base_weeks"],
        "Dryup_Pct":        res["dryup_pct"],
        "Breakout_Vol_Pct": res["breakout_vol_pct"],
        "VCP_Checks":       vcp.checks_str(res["checks"]),
        "Breakout_Days_Ago": res["breakout_days"],
    }


# CSV に追加する RS 線の列
RS_LINE_COLUMNS = ["RS_Line_New_High", "RS_Line_Lead", "RS_Line_Pct_From_High"]


def rs_line(close: pd.Series, bench: pd.Series | None, days: int = RS_LINE_DAYS) -> dict:
    """
    RS 線（株価 ÷ S&P500）の 52 週新高値。
      RS_Line_New_High       今日の RS 線が直近 52 週の最高値
      RS_Line_Lead           RS 線は新高値なのに、株価はまだ 52 週高値を更新していない（ブレイク前の先行サイン）
      RS_Line_Pct_From_High  RS 線の 52 週高値からの位置（%、0 = 新高値）
    """
    empty = {c: None for c in RS_LINE_COLUMNS}
    if bench is None or close is None or len(close) < days:
        return empty
    b = bench.reindex(close.index).ffill()
    rs = (close / b).dropna()
    if len(rs) < days or rs.iloc[-1] <= 0:
        return empty
    w, cw = rs.iloc[-days:], close.iloc[-days:]
    hi = float(w.max())
    at_high = float(rs.iloc[-1]) >= hi * (1 - 1e-9)
    price_high = float(cw.iloc[-1]) >= float(cw.max()) * (1 - 1e-9)
    return {
        "RS_Line_New_High":      bool(at_high),
        "RS_Line_Lead":          bool(at_high and not price_high),
        "RS_Line_Pct_From_High": round((float(rs.iloc[-1]) / hi - 1) * 100, 1),
    }


def _flag(v) -> bool:
    """CSV から読んだ True / False（文字列・NaN も含む）を bool に"""
    if isinstance(v, str):
        return v.strip().lower() == "true"
    return bool(v) if v is not None and v == v else False


def previous_tickers(date_str: str, results_dir: str = "results") -> set | None:
    """直近の過去結果の銘柄集合（互換用）。無ければ None"""
    past = past_passes(date_str, results_dir)
    return past[0] if past else None


# ─────────────────────────────────────────────────────────────
# 6. HTML レポート生成（カード + ミニチャート / 表）
# ─────────────────────────────────────────────────────────────

VCP_NOTE = f"""
<details class="vcp-note fold">
  <summary>VCP（買い場）・RS線の判定基準</summary>
  <ul>
    <li><b>期</b> ベース期間 {vcp.MIN_BASE_DAYS // 5} 週間以上、収縮 {vcp.MIN_CONTRACTIONS} 回以上
      （ベースの始点は直近1年の最高値。最も深い収縮から右側を数える）</li>
    <li><b>収</b> 最後の収縮が最初の収縮の半分以下で、回を追うごとにおおむね小さくなっている</li>
    <li><b>枯</b> 直近 {vcp.DRYUP_DAYS} 日の平均出来高が 50 日平均の {vcp.DRYUP_RATIO:.0%} 以下（出来高の枯渇）</li>
    <li><b>深</b> 最初の収縮が {vcp.MAX_FIRST_DEPTH:.0f}% 以下、最後の収縮が {vcp.MAX_LAST_DEPTH:.0f}% 以下</li>
    <li><b>出</b> ブレイク日の出来高が 50 日平均の {vcp.BREAKOUT_VOL:.1f} 倍以上（ブレイクした日だけ判定）</li>
  </ul>
  <p><span class="vb vs{vcp.BREAKOUT}">本日ブレイク</span> 4条件を満たしたベースを、今日の終値でピボット（最後の収縮の高値）を上抜け、出来高も条件を満たした。
     ピボットから +{vcp.NEAR_PIVOT_PCT:.0f}% までが買える範囲の目安</p>
  <p><span class="vb vs{vcp.RECENT}">直近ブレイク</span> {vcp.RECENT_DAYS} 営業日前までに出来高を伴ってブレイクし、今もピボット〜+{vcp.NEAR_PIVOT_PCT:.0f}% の買える範囲にある</p>
  <p><span class="vb vs{vcp.NEAR}">ブレイク待ち</span> 4条件を満たし、ピボットまで {vcp.NEAR_PIVOT_PCT:.0f}% 以内。場中にピボットを抜けたら買い候補</p>
  <p><span class="vb vs{vcp.LOWVOL_BREAKOUT}">出来高不足のブレイク</span> ピボットを抜けたが出来高が足りない（だましに注意）
     ・ <span class="vb vs{vcp.EXTENDED}">ブレイク後 +5%超</span> 直近ブレイク後に上がりすぎて買い場を過ぎた
     ・ <span class="vb vs{vcp.FAILED}">ピボット割れ</span> 直近ブレイク後にピボットを割り込んだ（だましの可能性）
     ・ <span class="vb vs{vcp.FORMING}">VCP形成中</span> 4条件は満たすが、ピボットまで {vcp.NEAR_PIVOT_PCT:.0f}% 超</p>
  <p><span class="rlb rl2">RS線 先行</span> RS線（株価 ÷ S&amp;P500）が52週の新高値なのに、株価はまだ52週高値を更新していない。
     市場より強い状態が続いている、ブレイク前の先行サイン
     ・ <span class="rlb rl1">RS線 新高値</span> RS線が52週の新高値（株価も新高値）</p>
  <p class="mu">日足の高値・安値・出来高から機械的に判定した目安です。形がいびつなチャートは見落とし・誤検出があるので、
     最終判断は TradingView のチャートで確認してください。</p>
</details>
"""


def _vcp_fields(r) -> dict:
    """CSV の VCP 列 → HTML 用の値（列が無い古い CSV でも動くようにする）"""
    key = r.get("VCP_Status")
    status = vcp.STATUS_FROM_KEY.get(key if isinstance(key, str) else "", vcp.NONE)
    ck = r.get("VCP_Checks")
    ck = ck if isinstance(ck, str) else ""
    pp = rh._num(r.get("Pivot_Pct"), 1)
    n_ok = ck[:4].count("1")
    vd = r.get("Contractions")
    if isinstance(vd, str):
        parts = vd.split("/")
        # 収縮が多いと表がはみ出すので「最初 → … → 最後の 2 回」に省略
        vd = "→".join(parts if len(parts) <= 4 else [parts[0], "…", *parts[-2:]])
    else:
        vd = None
    return {
        "vs": status,
        "vk": vcp.sort_key(status, pp, n_ok),
        "pv": rh._num(r.get("Pivot")),
        "pp": pp,
        "vd": vd,
        "bw": rh._num(r.get("Base_Weeks"), 1),
        "dy": rh._num(r.get("Dryup_Pct"), 0),
        "bv": rh._num(r.get("Breakout_Vol_Pct"), 0),
        "bd": int(r["Breakout_Days_Ago"]) if pd.notna(r.get("Breakout_Days_Ago")) else None,
        "ck": ck,
        "cn": n_ok if ck else None,
    }


def _rs_line_fields(r) -> dict:
    """CSV の RS 線の列 → HTML 用の値"""
    rlh, rll = _flag(r.get("RS_Line_New_High")), _flag(r.get("RS_Line_Lead"))
    rlp = rh._num(r.get("RS_Line_Pct_From_High"), 1)
    return {
        "rlh": rlh,
        "rll": rll,
        "rlp": rlp,
        # 並べ替えキー: 先行 → 新高値 → RS 線の高値に近い順
        "rk":  None if rlp is None else (200 if rll else 100 if rlh else 0) + rlp,
    }


F4_VCP = {"breakout": 4, "recent_breakout": 4, "near_pivot": 4, "breakout_low_volume": 3, "forming": 2,
          "failed_breakout": 1, "extended": 1}
MA200_LONG = 105      # 200 日線が 5 か月（105 営業日）前より上か


def f4_ranks(r, close: pd.Series | None) -> dict:
    """
    4 項目ランク（トレンド・RS・業績・VCP。4=A 〜 1=D）と合計（RS を 2 倍、20 点満点）。
    Minervini Markets 360 の Fab 5（TPR・RPR・ESR・VCP）の計算方法は公開されていないため、公開データで作った代わりの指標。
      トレンド  次のうち満たす数（3 つ以上 A / 2 つ B / 1 つ C / なし D）: 52 週高値から 10% 以内・52 週安値から +100% 以上・
                200 日線が 5 か月前より上・1〜2 回目のベース（8 条件は一覧の全銘柄が満たしている）
      RS        RS ランク 95 以上 A / 90 以上 B / 85 以上 C。RS 線が新高値なら 1 つ上げる
      業績      ◎ A / ○ B / △ C / ✕ D     VCP  ブレイク・ブレイク待ち A / 出来高不足 B / 形成中 C / 失敗・伸びすぎ D
    """
    num = lambda k: rh._num(r.get(k), 2)      # noqa: E731
    px, lo, rs, bc = num("Price"), num("52W_Low"), num("RS_Rank") or 0, num("Base_Count")
    far = num("Pct_From_52W_High")
    up5 = False
    if close is not None and len(close) >= 200 + MA200_LONG:
        up5 = float(close.iloc[-200:].mean()) > float(close.iloc[-200 - MA200_LONG:-MA200_LONG].mean())
    n = sum((far is not None and far >= -10, bool(px and lo and px >= lo * 2), up5, bool(bc and bc <= 2)))
    t = min(n, 3) + 1
    rp = 4 if rs >= 95 else 3 if rs >= 90 else 2 if rs >= 85 else 1
    if _flag(r.get("RS_Line_New_High")):
        rp = min(rp + 1, 4)
    fg, st = r.get("Fund_Grade"), r.get("VCP_Status")
    es = {"A": 4, "B": 3, "C": 2, "D": 1}.get(fg) if isinstance(fg, str) else None
    vc = F4_VCP.get(st) if isinstance(st, str) else None
    return {"f4": [t, rp, es, vc], "fs": t + rp * 2 + (es or 0) + (vc or 0)}


EPS_FLAGS = ("turn", "loss", "lossw")


def _gv(x):
    """業績の伸び率（%）。前年が赤字のときの "turn"（黒字化）/ "loss" / "lossw"（赤字拡大）はそのまま"""
    if isinstance(x, str):
        if x in EPS_FLAGS:
            return x
    return rh._num(x, 1)


def _fund_fields(r) -> dict:
    """CSV の業績・注目度の列 → HTML 用の値（列が無い古い CSV では何も出さない）"""
    if "Fund_Grade" not in r:
        return {}
    fg = r.get("Fund_Grade")
    ps = rh._num(r.get("Pick_Score"), 0)
    return {
        "fg":  fundamentals.GRADE_SCORE.get(fg) if isinstance(fg, str) else None,
        "fe":  [_gv(r.get(c)) for c in ("EPS_Growth", "EPS_Growth_Prev", "EPS_Growth_Prev2")],
        "fr":  _gv(r.get("Revenue_Growth")),
        "fee": rh._num(r.get("EPS_Est_Growth"), 1),
        "fre": rh._num(r.get("Revenue_Est_Growth"), 1),
        "ps":  int(ps) if ps is not None else None,
    }


PICK_REGIME = {
    market_env.GOOD:    "出来高を伴ってピボットを上抜けた日に買います。",
    market_env.CAUTION: "新規は少なめに。目安は1銘柄まで、株数も控えめに。",
    market_env.BAD:     "今日は見送り。地合いが良くなったときの候補です。",
}


def picks_html(top: list[dict], names: dict, regime: str | None = None, close_map: dict | None = None) -> str:
    """今日の注目（picks.top の結果）のセクション。1 銘柄 1 行で、押すと損切りと理由を開く"""
    if not top:
        return ""
    close_map = close_map or {}
    items = []
    for x in top:
        t = html.escape(x["t"])
        pv, px, lim, stop = x.get("pivot"), x.get("price"), x.get("limit"), x.get("stop")
        close = close_map.get(x["t"])
        chg = rh.day_change(close) if close is not None else None
        lo = x["score"] < picks.PICK_MIN
        if pv and px is not None and px < pv:
            buy = f"${pv:,.2f} を上抜けたら買い"
        elif lim:
            buy = f"買えるのは ${lim:,.2f} まで"
        else:
            buy = ""
        kv = [("買う上限", f"${lim:,.2f}" if lim else ""),
              ("損切り", f"${stop:,.2f}（−{picks.STOP_PCT:g}%）" if stop else "")]
        items.append(
            f'<li><details class="pk"><summary><span class="pk-id"><span class="pk-t">{t}</span>'
            f'<span class="pk-nm">{html.escape(names.get(x["t"], ""))}</span></span>'
            f'<span class="pk-c">{rh.mini_svg(close)}</span>'
            '<span class="pk-p num">' + (f"<span>${px:,.2f}</span>" if px is not None else "")
            + (f'<span class="{"up" if chg > 0 else "dn" if chg < 0 else "mu"}">{chg:+.2f}%</span>' if chg is not None else "")
            + f'</span><span class="pk-f"><span>{html.escape(buy)}</span><span class="num">'
            + (f'<span class="pk-lo" title="{picks.PICK_MIN}点未満。10年の検証では候補全体と同じ程度の成績">目安未満</span>' if lo else "")
            + f'<span class="pk-sc{" lo" if lo else ""}">{x["score"]}点</span></span></span></summary>'
            '<div class="pk-b"><dl class="kv2">'
            + "".join(f'<div><dt>{k}</dt><dd class="num">{html.escape(v)}</dd></div>' for k, v in kv if v)
            + f'</dl><p>{html.escape("・".join(x["why"]))}</p>'
            f'<a class="btn" href="https://jp.tradingview.com/chart/?symbol={t}" target="_blank" rel="noopener">TradingView で見る</a>'
            '</div></details></li>')
    note = PICK_REGIME.get(regime, "")
    return (
        f'<section class="picks"><h2>今日の注目</h2>'
        f'<p class="pk-rg">{html.escape(note)}タップすると、理由と損切りが開きます。</p>'
        '<ol>' + "".join(items) + '</ol>'
        '<details class="fold"><summary>採点のしかた</summary><p>'
        f'買い場・RS・業種・業績を自動で採点した（100点満点）上位{len(top)}銘柄です。<br>'
        '買い場 30点（VCPのブレイク・ブレイク待ち、または3か月高値の近くで値動きが締まっている）・'
        'RS 15点（95以上 15／90以上 10／85以上 5）・RS線 10点（先行 10／新高値 5）・'
        '業種 15点（新高値の業種ランキング10位以内 15／20位以内 8）・業績 30点（◎ 30／○ 15）。<br>'
        f'対象外：決算まで{picks.EARN_DAYS}日以内・業績✕・ピボット（3か月高値）から+{picks.CHASE_MAX:g}%超・ブレイク失敗。<br>'
        f'{picks.PICK_MIN}点未満は「目安未満」：10年の検証で、{picks.PICK_MIN}点以上は PF 1.27、未満は 1.11〜1.12（候補全体 1.13）。<br>'
        '業績 ◎＝EPS（調整後）の前年同期比 +25%以上で前の期より加速、かつ売上 +15%以上 ／ ○＝どちらか一方 ／ '
        '△＝どちらも満たさない ／ ✕＝EPSか売上が前年割れ。<br>'
        '自動の目安です。買う前に週足・日足のチャートと出来高（50日平均以上）を確認してください。</p></details>'
        '</section>'
    )


TRACK_STATE = {"wait": "上抜け待ち", "skip": "買えず", "open": "保有中", "stop": "損切り", "target": "利確", "time": "60日"}
TRACK_SHOW_DAYS = 10   # 銘柄ごとの結果を出す日数（新しい順）


def _trk_chip(x: dict) -> str:
    st, r = x["state"], x.get("result")
    if r is None:
        cls, txt = "mu", TRACK_STATE[st]
    else:
        cls = "up" if r > 0 else "dn" if r < 0 else "mu"
        txt = f"{TRACK_STATE[st]} {r:+.1f}%"
    tip = f'{x["score"]}点・ピボット ${x["pivot"]:,.2f}'
    return (f'<span class="tk-c" title="{html.escape(tip)}"><b>{html.escape(x["t"])}</b>'
            f'<span class="num {cls}">{html.escape(txt)}</span></span>')


def track_html(trk: dict | None) -> str:
    """今日の注目の答え合わせ（picks.track の結果）。まだ記録が無ければ出さない"""
    if not trk or not trk.get("days"):
        return ""
    g = trk["groups"]
    rows = []
    for key, label in (("top", f"上位{picks.TOP_N}"), ("hi", f"{picks.PICK_MIN}点以上"), ("all", "候補全体")):
        s = picks.track_stats(g.get(key, []))
        if not s["n"]:
            continue
        avg = "—" if s["avg"] is None else f'<b class="{"up" if s["avg"] > 0 else "dn"}">{s["avg"]:+.2f}%</b>'
        op = f'<small>（保有中 {s["open"]}）</small>' if s["open"] else ""
        rows.append(
            f'<tr><th>{label}</th><td class="r num">{s["n"]}</td><td class="r num">{s["bought"]}{op}</td>'
            f'<td class="r num">{"—" if s["win"] is None else str(s["win"]) + "%"}</td>'
            f'<td class="r num">{avg}</td><td class="r num">{"—" if s["pf"] is None else s["pf"]}</td></tr>')
    st_top = picks.track_stats(g.get("top", []))
    head = (f'{len(trk["days"])}日分・上位{picks.TOP_N}の平均 '
            + ("—" if st_top["avg"] is None else f'{st_top["avg"]:+.2f}%'))
    days = "".join(
        f'<tr><td class="num">{int(d["date"][5:7])}/{int(d["date"][8:])}</td>'
        f'<td><div class="tk-cs">{"".join(_trk_chip(x) for x in d["picks"])}</div></td></tr>'
        for d in trk["days"][:TRACK_SHOW_DAYS])
    return (
        '<section class="trk"><details class="fold"><summary>今日の注目のその後（答え合わせ）'
        f'<span class="mu">{html.escape(head)}</span></summary>'
        '<p class="mu">これまでに出した上位を、10年の検証と同じルールで当てはめた結果：ピボットを上抜けたら買う'
        f'（{picks.WAIT_DAYS}営業日待つ・+{picks.CHASE_MAX:g}%超は買わない）→ −{picks.STOP_PCT:g}% で損切り、'
        f'+{picks.TARGET_PCT:g}% で利確、どちらも無ければ{picks.HOLD_DAYS}営業日後に売る。保有中は今日の終値で評価。'
        f'同じ銘柄は{picks.REPICK_DAYS}営業日のあいだ数え直さない。件数が少ないうちは参考程度に。</p>'
        '<div class="hs-wrap"><table class="tk-s"><thead><tr><th></th><th class="r">件数</th><th class="r">買えた</th>'
        '<th class="r">勝率</th><th class="r">平均損益</th><th class="r">PF</th></tr></thead><tbody>'
        + "".join(rows) + '</tbody></table></div>'
        f'<table class="tk-d"><tbody>{days}</tbody></table>'
        '</details></section>'
    )


def generate_html(df: pd.DataFrame, run_dt: str, close_map: dict | None = None,
                  prev: set | None = None, mkt_date: str = "",
                  past: list[set] | None = None, market: str = "", badge: str = "",
                  fx: float | None = None, regime: str | None = None,
                  today: date | None = None, track: dict | None = None) -> str:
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

    rows = []
    for _, r in df.iterrows():
        t = str(r["Ticker"])
        close = close_map.get(t)
        rows.append(dict({
            "t":   t,
            "n":   rh.clean_company(r.get("Company", "")),
            "s":   sector_ja(r.get("Sector")),
            "i":   industry_ja(r.get("Industry")),
            "ir":  int(r["Industry_Rank"]) if pd.notna(r.get("Industry_Rank")) else None,
            "th":  r.get("Theme") if isinstance(r.get("Theme"), str) and r.get("Theme") else None,
            "tr":  int(r["Theme_Rank"]) if pd.notna(r.get("Theme_Rank")) else None,
            "ed":  r.get("Earnings_Date") if isinstance(r.get("Earnings_Date"), str) and r.get("Earnings_Date") else None,
            "p":   rh._num(r["Price"]),
            "d":   rh.day_change(close),
            "rs":  rh._num(r["RS_Rank"], 1),
            "h":   rh._num(r["Pct_From_52W_High"], 1),
            "sk":  pass_streak(t, past) if has_past else None,
            "new": bool(has_past and t not in prev),
            "ch":  rh.chart_payload(close),
            "bc":  int(r["Base_Count"]) if pd.notna(r.get("Base_Count")) and r.get("Base_Count") else None,
        }, **_vcp_fields(r), **_rs_line_fields(r), **_fund_fields(r), **f4_ranks(r, close)))
    top =picks.top(df.to_dict("records"), today or date.today()) if count else []
    # 以前は上に数字のパネル（本日ブレイク・RS線 新高値など）を並べていたが、絞り込みボタンと同じ内容だったので
    # ボタンに件数を付けてまとめた。通過銘柄数の前回比だけ一覧の件数の横に出す
    cnote = f"前回比 {count - len(prev):+d}" if has_past else ""

    cols = [
        {"k": "t",  "label": "ティッカー", "type": "ticker"},
        {"k": "n",  "label": "会社名",   "type": "name", "hm": True},
        {"k": "s",  "label": "セクター", "type": "sector", "hm": True},
        {"k": "ir", "label": "業種（順位）", "short": "業種", "type": "industry", "num": True, "asc": True},
        {"k": "p",  "label": "株価",     "type": "price", "num": True},
        {"k": "d",  "label": "前日比",   "type": "chg",   "num": True},
        {"k": "rs", "label": "RSランク", "short": "RS", "type": "rs", "num": True},
        {"k": "h",  "label": "高値比",   "type": "high",  "num": True},
        {"k": "rk", "label": "RS線",     "type": "rsline", "num": True},
        # VCP（買い場）の自動判定
        {"k": "vk", "label": "VCP",      "type": "vcp",   "num": True},
        {"k": "pp", "label": "ピボットまで", "short": "ピボット", "type": "pivot", "num": True},
        {"k": "pv", "label": "ピボット", "type": "price", "num": True, "hm": True},
        {"k": "vd", "label": "収縮（%）", "type": "text",  "hm": True},
        {"k": "bw", "label": "ベース",   "type": "weeks", "num": True, "hm": True},
        {"k": "dy", "label": "出来高 5日/50日", "type": "pct0", "num": True, "hm": True},
        {"k": "cn", "label": "VCP条件",  "type": "checks", "num": True, "hm": True},
        # ステージ 2 の上昇が始まってから何回目のベースか（1〜2 回目が有利、4 回目以降は失敗しやすい）
        {"k": "fs", "label": "4項目ランク", "short": "4項目", "type": "f4", "num": True, "hm": True},
        {"k": "bc", "label": "ベース回数", "short": "ベース", "type": "basen", "num": True, "asc": True},
        {"k": "ek", "label": "決算まで", "type": "earn", "num": True, "asc": True},
        # 業績（EPS・売上の前年同期比）と今日の注目の点数
        {"k": "fg", "label": "業績", "type": "fund", "num": True},
        {"k": "ps", "label": "注目度", "type": "score", "num": True, "hm": True},
        # 株数の目安（ブラウザに保存した資金・リスクの設定から計算。設定が無ければ空欄）
        {"k": "sz", "label": "株数（目安）", "type": "size", "num": True, "hm": True},
    ]
    sorts = [
        ["vk", "買い場に近い順（VCP）", "desc"],
        ["ps", "注目度（自動採点）が高い順", "desc"],
        ["fs", "4項目ランクが高い順（RS重視）", "desc"],
        ["fg", "業績が良い順", "desc"],
        ["rk", "RS線 新高値（先行を優先）", "desc"],
        ["ir", "業種が強い順（新高値の業種順位）", "asc"],
        ["tr", "テーマが強い順（新高値のテーマ順位）", "asc"],
        ["ek", "決算が近い順", "asc"],
        ["bc", "ベースの回数が少ない順", "asc"],
        ["rs", "RSランク順", "desc"], ["h", "高値に近い順", "desc"],
        ["d", "前日比 上昇順", "desc"], ["d", "前日比 下落順", "asc"],
        ["p", "株価 高い順", "desc"], ["t", "ティッカー順", "asc"],
    ]
    filters = [
        {"id": "vcp3", "k": "vs", "min": vcp.NEAR, "label": "買い場が近い", "main": True},
        {"id": "vcp1", "k": "vs", "min": vcp.FORMING, "label": "VCPの形あり"},
        {"id": "rll",  "k": "rll", "flag": True, "label": "RS線 先行"},
        {"id": "rlh",  "k": "rlh", "flag": True, "label": "RS線 新高値"},
        {"id": "lead", "k": "ir",  "max": LEADER_TOP, "label": "強い業種", "main": True},
        {"id": "noer", "k": "ek", "min": EARNINGS_WARN_DAYS + 1, "nullok": True,
         "label": f"決算まで{EARNINGS_WARN_DAYS // 7}週間超"},
        {"id": "fund", "k": "fg", "min": 2, "label": "業績 ◎○", "main": True},
        {"id": "rs90", "k": "rs", "min": 90, "label": "RS 90以上", "main": True},
        {"id": "h5",   "k": "h",  "min": -5, "label": "高値から5%以内"},
        {"id": "bc2",  "k": "bc", "max": 2, "label": "1〜2回目のベース"},
    ]
    if has_past:
        cols.insert(6, {"k": "sk", "label": "連続通過", "type": "streak", "num": True, "hm": True})
        sorts[2:2] = [["sk", "連続通過日数 長い順", "desc"], ["sk", "連続通過日数 短い順", "asc"]]
        filters.append({"id": "new", "k": "new", "flag": True, "label": "新規のみ"})

    cfg = {"cols": cols, "card": ["rs", "h", "bc"], "row": [["rs", "RS", "44px"], ["f4", "4項目ランク", "84px"], ["tag", "買い場", "134px"], ["ed", "決算", "46px"]],
           "sorts": sorts, "sort": "vk", "dir": "desc",
           "filters": filters, "cnote": cnote, "vcp": {str(k): v for k, v in vcp.STATUS_LABEL.items()},
           "lead": LEADER_TOP, "fx": fx, "er_warn": EARNINGS_WARN_DAYS, "regime": regime,
           "dates": rh.chart_dates(close_map)}

    return rh.render_page(
        title="ミネルヴィニ・トレンドテンプレート",
        run_dt=run_dt,
        mkt_date=mkt_date,
        kpis=[],
        rows=rows,
        cfg=cfg,
        market=market,
        before_list=picks_html(top, {str(t): rh.clean_company(n) for t, n in zip(df["Ticker"], df["Company"])}
                               if count else {}, regime, close_map) + track_html(track) + VCP_NOTE
                    + '<a class="golink" href="new_highs_sector.html">52週新高値が多い業種を見る</a>',
        holdings=True,
        list_title="通過銘柄",
        list_note=("4項目ランクは、左からトレンド・RS・業績・VCP。"
                   f"強い業種は、新高値の業種ランキング{LEADER_TOP}位以内。"
                   f"通過銘柄は、トレンドテンプレートの8条件すべてを満たす銘柄（RSランク80以上）・株価 ${MIN_PRICE:.0f} 以上かつ "
                   f"{VOLUME_DAYS}日平均出来高 {MIN_AVG_VOLUME // 10000} 万株以上です。"),
        footer="ミネルヴィニ（Mark Minervini）のトレンドテンプレートによる米国株スクリーニング — 自動生成レポート",
    )


# ─────────────────────────────────────────────────────────────
# main
# ─────────────────────────────────────────────────────────────

def load_industry_rank(date_str: str, results_dir: str = "results", kind: str = "industry") -> dict:
    """同じ取引日の業種別（kind="theme" ならテーマ別）ランキング（new_highs_sector.py の出力）から
    {分類: 順位}。無ければ空"""
    path = os.path.join(results_dir, f"new_highs_{kind}_{date_str}.csv")
    try:
        return new_highs_sector.group_ranks(pd.read_csv(path), kind.capitalize())
    except (FileNotFoundError, ValueError, KeyError):
        return {}


def main(md=None, env: dict | None = None, date_str: str | None = None,
         industry_rank: dict | None = None, theme_rank: dict | None = None):
    """
    md（market_data.MarketData）/ env（market_env.compute の結果）を渡すと
    株価を取り直さずに使う（run_daily.py から呼ぶ場合）。単体で実行した場合は自分で取得する。
    industry_rank（{業種: 新高値の業種ランキングの順位}）を渡さないときは、同じ日の CSV があれば読む。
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
    bench = md.index_close.get(RS_LINE_BENCH)
    if bench is None:
        log.warning("S&P500 を取得できなかったため、RS 線の判定を省略します")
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
        row.update(vcp_columns(close, md.high.get(sym), md.low.get(sym), volume_map.get(sym)))
        row.update(rs_line(close, bench))
        row.update(picks.setup_columns(close, md.high.get(sym), md.low.get(sym), volume_map.get(sym)))
        try:
            row["Base_Count"] = vcp.base_count(close)
        except Exception as exc:   # 1 銘柄の失敗で全体を止めない
            log.warning(f"ベースの回数の判定に失敗: {exc}")
        results.append(row)
    log.info(f"流動性フィルタで除外: {illiquid} 銘柄（株価 ${MIN_PRICE:.0f} 未満 または 出来高不足）")
    n_vcp = sum(1 for r in results if r.get("VCP_Status") in ("breakout", "recent_breakout", "near_pivot"))
    log.info(f"VCP: 本日ブレイク・直近ブレイク・ブレイク待ち {n_vcp} 銘柄")

    # ── セクター / 業種（キャッシュ共有: results/sector_cache.json）──
    if results:
        cache      = sector_data.load_cache()
        sector_map = sector_data.fetch_sectors([r["Ticker"] for r in results], cache)
        sector_data.save_cache(cache)
        for r in results:
            r["Sector"], r["Industry"] = sector_map[r["Ticker"]]
            r["Theme"] = sector_data.theme_of(cache.get(r["Ticker"]))

    # ── 次の決算日（決算の直前に新規で買わないため。キャッシュ: results/earnings_cache.json）──
    if results:
        ecache = earnings.load_cache()
        edates = earnings.fetch_earnings([r["Ticker"] for r in results], ecache)
        earnings.save_cache(ecache)
        for r in results:
            r["Earnings_Date"] = edates.get(r["Ticker"])

    # ── 業績（EPS・売上の前年同期比。キャッシュ: results/fundamentals_cache.json）──
    if results:
        fcache = fundamentals.load_cache()
        funds = fundamentals.fetch([r["Ticker"] for r in results], fcache)
        fundamentals.save_cache(fcache)
        for r in results:
            r.update(fundamentals.columns(funds.get(r["Ticker"])))

    # ── 業種の順位（新高値の業種別ランキング。新高値の銘柄が無い業種は空欄）──
    if industry_rank is None:
        industry_rank = load_industry_rank(date_str)
    if not industry_rank:
        log.warning("業種ランキングが無いため、業種の順位を省略します")
    if theme_rank is None:
        theme_rank = load_industry_rank(date_str, kind="theme")
    for r in results:
        r["Industry_Rank"] = industry_rank.get(r.get("Industry"))
        r["Theme_Rank"] = theme_rank.get(r.get("Theme"))

    # ── 今日の注目（買い場・RS・業種・業績の自動採点）──
    today = date.today()
    for r in results:
        sc = picks.score(r, today)
        r["Pick_Score"] = sc["score"] if sc else None

    # ── 結果 DataFrame 整形 ──────────────────────────────────
    # 既存列の並びは変えず、追加列は末尾に足す（CSV 利用側の互換性維持）
    cols = [
        "Ticker", "Company", "Price", "RS_Rank",
        "Pct_From_52W_High", "MA50", "MA150", "MA200",
        "52W_High", "52W_Low", "Sector", "Industry", "Avg_Volume_50",
        *VCP_COLUMNS, *RS_LINE_COLUMNS, "Industry_Rank", "Theme", "Theme_Rank", "Earnings_Date",
        *picks.SETUP_COLUMNS, *fundamentals.FUND_COLUMNS, "Pick_Score", "Base_Count",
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

    # 今日の注目の答え合わせ（過去の結果ファイルの上位が、その後どうなったか）
    try:
        trk = picks.track(close_map, md.high, md.low, before=date_str)
    except Exception as exc:
        log.warning(f"今日の注目の答え合わせに失敗: {exc}")
        trk = None

    html = generate_html(df, run_dt, close_map=close_map, mkt_date=mkt_date, past=past,
                         market=rh.market_html(env, market_env.previous(env)),
                         badge=rh.market_badge(env), fx=getattr(md, "usdjpy", None),
                         regime=(market_env.verdict(env) or {}).get("level"), track=trk)
    with open("docs/index.html", "w", encoding="utf-8") as fh:
        fh.write(html)
    log.info("HTML レポート保存: docs/index.html")

    return df


if __name__ == "__main__":
    main()
