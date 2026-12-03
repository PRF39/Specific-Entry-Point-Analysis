#!/usr/bin/env python3
"""
HTML レポート共通部品（screening.py / new_highs_sector.py 共通）

- ページ間ナビゲーション付きヘッダー
- KPI カード
- 銘柄リスト: カード表示（ミニチャート付き）/ 表表示の切替、検索・セクター絞り込み・並べ替え
銘柄データは JSON として HTML に埋め込み、ブラウザ側の JS で描画する。
"""

import html
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone

import pandas as pd

import market_env

JST        = timezone(timedelta(hours=9))
CHART_DAYS = 126   # ミニチャートの表示期間（約 6 か月）
_B32       = "0123456789abcdefghijklmnopqrstuv"
UNKNOWN    = "Unknown"

PAGES = [
    ("index.html",            "トレンドテンプレート"),
    ("new_highs_sector.html", "52週新高値セクター"),
]


# ────────────────────────────────────────────────────────────
# データ整形ヘルパー
# ────────────────────────────────────────────────────────────

def now_jst() -> str:
    return datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")


def market_date(close_map: dict) -> str:
    """株価データの最終日付（米国の取引日）"""
    last = [s.index[-1] for s in close_map.values() if len(s)]
    return max(last).strftime("%Y-%m-%d") if last else ""


_NAME_SUFFIX = re.compile(
    r"[\s,]+(Class [A-Z]\s+)?(Common Stock|Common Shares|Ordinary Shares|"
    r"American Depositary Shares?|Depositary Shares?)\b.*$",
    re.I,
)


def clean_company(name) -> str:
    """'Moderna, Inc. - Common Stock' → 'Moderna, Inc.'"""
    if not isinstance(name, str) or name in ("", "nan"):
        return ""
    s = name.split(" - ")[0]
    s = _NAME_SUFFIX.sub("", s)
    return s.strip()


def _num(v, nd=2):
    """JSON 用の数値（NaN → None、-0.0 → 0.0）"""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    f = round(f, nd)
    return 0.0 if f == 0 else f


def day_change(close: pd.Series):
    """前日比 (%)"""
    if close is None or len(close) < 2 or close.iloc[-2] <= 0:
        return None
    return _num((close.iloc[-1] / close.iloc[-2] - 1) * 100, 2)


def chart_payload(close: pd.Series, days: int = CHART_DAYS, ma200: bool = True):
    """
    ミニチャート用データ。株価・50日線・200日線を共通スケールで 0〜1023 に正規化し、
    1 点 2 文字の文字列に詰めてサイズを抑える（実際の値は lo / hi だけ持つ）。
    e は最後の点の日付（買った日の目印の位置合わせに使う。chart_dates と対応）
    """
    if close is None:
        return None
    close = close.dropna()
    if len(close) < 30:
        return None

    series = {
        "c":   close.iloc[-days:],
        "m50": close.rolling(50).mean().iloc[-days:],
    }
    m200 = close.rolling(200).mean().iloc[-days:] if ma200 else None
    if m200 is not None and m200.notna().all():
        series["m200"] = m200

    allv = pd.concat(list(series.values())).dropna()
    lo, hi = float(allv.min()), float(allv.max())
    span = (hi - lo) or 1.0

    def enc(s: pd.Series) -> str:
        # 1 点 = 2 文字（32 進 2 桁, 0〜1023）。欠損は "--"
        out = []
        for v in s:
            if pd.isna(v):
                out.append("--")
            else:
                n = int(round((float(v) - lo) / span * 1023))
                out.append(_B32[n >> 5] + _B32[n & 31])
        return "".join(out)

    out = {k: enc(s) for k, s in series.items()}
    out["lo"] = _num(lo, 2)
    out["hi"] = _num(hi, 2)
    out["e"] = close.index[-1].strftime("%Y-%m-%d")
    return out


def chart_dates(close_map: dict, days: int = CHART_DAYS) -> list:
    """ミニチャートの日付（直近 days 営業日）。最終日がいちばん新しく、いちばん長い銘柄の日付を使う"""
    best = None
    for s in close_map.values():
        if s is None or not len(s):
            continue
        if best is None or (s.index[-1], len(s)) > (best.index[-1], len(best)):
            best = s
    # 少し多めに持つ（最後の日が古い銘柄の左端も合わせられるように）
    return [] if best is None else [d.strftime("%Y-%m-%d") for d in best.index[-(days + 20):]]


# ────────────────────────────────────────────────────────────
# ページ生成
# ────────────────────────────────────────────────────────────

CSS = """
:root{
  --bg:#0d1117;--s:#161b22;--s2:#1c2230;--b:#30363d;--b2:#21262d;
  --t:#e6edf3;--m:#8b949e;--p:#a78bfa;
  --up:#22c55e;--up-bg:rgba(34,197,94,.14);
  --dn:#f87171;--dn-bg:rgba(248,113,113,.14);
  --y:#eab308;--ma50:#f59e0b;--ma200:#a78bfa;--line:#e6edf3;--pv:#38bdf8
}
*{box-sizing:border-box;margin:0;padding:0}
html{-webkit-text-size-adjust:100%}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Hiragino Sans','Yu Gothic UI',sans-serif;
     background:var(--bg);color:var(--t);font-size:14px;line-height:1.5}
a{color:inherit}
.num{font-variant-numeric:tabular-nums}

/* ヘッダー + ナビ */
header{background:var(--s);border-bottom:1px solid var(--b);position:sticky;top:0;z-index:30}
.hd{padding:.7rem 1rem .2rem;display:flex;flex-wrap:wrap;align-items:baseline;gap:.2rem .8rem}
.hd h1{font-size:1rem;font-weight:700;color:var(--p)}
.hd p{font-size:.7rem;color:var(--m)}
#reload{margin-left:auto;align-self:center;background:var(--s2);color:var(--t);border:1px solid var(--b);
        border-radius:6px;padding:.2rem .6rem;font-size:.75rem;cursor:pointer}
nav{display:flex;gap:.2rem;padding:0 .6rem;overflow-x:auto}
nav a{padding:.45rem .7rem;font-size:.78rem;color:var(--m);text-decoration:none;
      border-bottom:2px solid transparent;white-space:nowrap}
nav a:hover{color:var(--t)}
nav a.on{color:var(--t);border-bottom-color:var(--p);font-weight:600}

main{max-width:1500px;margin:0 auto}
/* KPI */
.kpi{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:.6rem;padding:.9rem 1rem}
.kc{background:var(--s);border:1px solid var(--b);border-radius:.6rem;padding:.55rem .8rem}
.kv{font-size:1.45rem;font-weight:800;color:var(--p)}
.kv small{font-size:.75rem;font-weight:600;margin-left:.3rem}
.kl{font-size:.68rem;color:var(--m)}
.kc.tap{cursor:pointer}
.kc.tap:hover{border-color:var(--p)}
.kc.on{border-color:var(--p);background:rgba(167,139,250,.15)}
.ktk{font-size:.7rem;color:var(--t);margin-top:.2rem;line-height:1.35;word-break:break-word}
.kclr{font:inherit;font-size:.72rem;color:var(--t);background:rgba(167,139,250,.15);border:1px solid var(--p);
  border-radius:999px;padding:.1rem .55rem;margin-right:.4rem;cursor:pointer}

h2{font-size:.78rem;color:var(--m);letter-spacing:.06em;padding:1rem 1rem .5rem;
   border-top:1px solid var(--b);display:flex;flex-wrap:wrap;gap:.3rem 1rem;align-items:baseline}
h2 .note{font-weight:400;letter-spacing:0;font-size:.7rem}

/* 色の意味をそろえる: 緑=良い/上昇, 赤=下落, グレー=中立 */
.up{color:var(--up)}.dn{color:var(--dn)}.mu{color:var(--m)}
.at{color:var(--up);font-weight:700}.near{color:var(--up)}
.rs-hi{color:var(--up);font-weight:700}.rs-mid{color:var(--y)}

/* ツールバー */
.tools{display:flex;flex-wrap:wrap;gap:.5rem;padding:0 1rem .7rem;align-items:center}
.tools input[type=search],.tools select{background:var(--s);color:var(--t);border:1px solid var(--b);
  border-radius:.45rem;padding:.4rem .6rem;font-size:.8rem;min-width:0}
.tools input[type=search]{flex:1 1 160px;max-width:260px}
.chip{display:inline-flex;align-items:center;gap:.3rem;font-size:.75rem;color:var(--m);
  border:1px solid var(--b);border-radius:999px;padding:.3rem .7rem;cursor:pointer;user-select:none;background:var(--s)}
.chip input{display:none}
.chip.on{color:var(--t);border-color:var(--p);background:rgba(167,139,250,.15)}
.seg{display:inline-flex;border:1px solid var(--b);border-radius:.45rem;overflow:hidden}
.seg button{background:var(--s);color:var(--m);border:0;padding:.4rem .7rem;font-size:.78rem;cursor:pointer}
.seg button.on{background:var(--p);color:#0d1117;font-weight:700}
.count{font-size:.75rem;color:var(--m);margin-left:auto}
.legend{font-size:.68rem;color:var(--m);padding:0 1rem .6rem;display:flex;gap:.9rem;flex-wrap:wrap}
.legend i{display:inline-block;width:14px;height:2px;vertical-align:middle;margin-right:.3rem}

/* カード表示 */
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:.6rem;padding:0 1rem 1rem}
.card{display:block;background:var(--s);border:1px solid var(--b);border-radius:.6rem;
      padding:.55rem .65rem .5rem;text-decoration:none;transition:border-color .15s}
.card:hover{border-color:var(--p)}
.c-top{display:flex;align-items:center;gap:.4rem;min-width:0}
.c-tk{font-weight:800;color:var(--p);font-size:.95rem}
.c-sec{margin-left:auto;font-size:.62rem;color:var(--m);background:var(--s2);border-radius:.3rem;
       padding:.05rem .35rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:55%}
.c-nm{font-size:.66rem;color:var(--m);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;height:1.1em}
.c-ind{display:flex;align-items:center;gap:.3rem;font-size:.64rem;color:var(--m);margin-top:.1rem;min-width:0}
.c-ind .in{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
/* 業種の順位（52週新高値の業種別ランキング）。上位ほど強調 */
.irb{flex:none;display:inline-block;font-size:.58rem;font-weight:700;border-radius:.25rem;padding:0 .3rem;white-space:nowrap}
.ir1{background:#f59e0b;color:#0d1117}
.ir2{background:rgba(245,158,11,.14);color:#f59e0b;border:1px solid rgba(245,158,11,.45)}
.ir3{background:var(--s2);color:var(--m)}
td.ind{font-size:.75rem;max-width:200px;overflow:hidden;text-overflow:ellipsis}
td.ind .irb{margin-right:.3rem}
.thb{flex:none;display:inline-block;font-size:.58rem;font-weight:700;border-radius:.25rem;padding:0 .3rem;
  white-space:nowrap;color:var(--pv);background:rgba(56,189,248,.1);border:1px solid rgba(56,189,248,.4)}
td.ind .thb{margin-right:.3rem}
.c-mid{display:flex;align-items:baseline;justify-content:space-between;margin-top:.1rem}
.c-chg{font-size:1.25rem;font-weight:800}
.c-px{font-size:.85rem;font-weight:600}
.c-ch{position:relative;height:72px;margin:.25rem 0 .2rem;border-radius:.3rem;overflow:hidden;
      background:linear-gradient(var(--b2),var(--b2)) 0 50%/100% 1px no-repeat}
.c-ch svg{display:block;width:100%;height:100%}
/* 上昇銘柄は左上・右下が空きやすいので、レンジ上限は左上・下限は右下に置く */
.c-ch .lb{position:absolute;font-size:.58rem;color:var(--m);background:rgba(13,17,23,.75);padding:0 .2rem;border-radius:.2rem}
.c-ch .lb.h{top:1px;left:2px}.c-ch .lb.l{bottom:1px;right:2px}
.c-ft{display:flex;justify-content:space-between;font-size:.7rem;color:var(--m);gap:.4rem}
.c-ft b{font-weight:700}
.c-sk{font-size:.6rem;color:var(--m)}
.chip[hidden]{display:none}
/* VCP */
.vb{display:inline-block;font-size:.6rem;font-weight:700;border-radius:.25rem;padding:.02rem .35rem;white-space:nowrap}
.vs7{background:var(--up);color:#0d1117}
.vs6{background:var(--up-bg);color:var(--up);border:1px solid rgba(34,197,94,.55)}
.vs5{background:rgba(56,189,248,.18);color:var(--pv);border:1px solid rgba(56,189,248,.5)}
.vs4{background:rgba(234,179,8,.15);color:var(--y)}
.vs3{background:var(--s2);color:var(--t)}
.vs2{background:var(--s2);color:var(--m)}
.vs1{background:var(--dn-bg);color:var(--dn)}
.rlb{display:inline-block;font-size:.58rem;font-weight:700;border-radius:.25rem;padding:0 .3rem;white-space:nowrap}
.rl2{background:#f472b6;color:#0d1117}
.rl1{background:rgba(244,114,182,.16);color:#f472b6;border:1px solid rgba(244,114,182,.45)}
.c-ch .c-tl{position:absolute;top:1px;left:2px;display:flex;align-items:center;gap:3px}
.c-ch .c-tl .lb{position:static}
/* 買った日の目印 */
.c-ch .bmk{position:absolute;top:1px;font-size:.55rem;font-weight:800;color:#0d1117;
  background:var(--p);border-radius:.2rem;padding:0 .2rem;line-height:1.3}
.badge.hb{background:var(--p)}
.c-vcp{display:flex;align-items:center;justify-content:space-between;gap:.3rem;font-size:.68rem;margin:-.05rem 0 .2rem}
/* 決算日（2 週間以内は警告）と株数の目安 */
.c-er{font-size:.66rem;margin:0 0 .15rem}
.c-er.warn{color:var(--dn);font-weight:700}
.c-sz{font-size:.66rem;color:var(--t);margin:0 0 .2rem;line-height:1.35}
.c-sz b{color:var(--p)}
.ckx i{font-style:normal;font-size:.62rem;display:inline-block;width:1.25em;text-align:center;border-radius:.2rem;margin-right:2px}
.ckx i.ok{background:var(--up-bg);color:var(--up)}
.ckx i.ng{background:var(--b2);color:var(--m);text-decoration:line-through}
.vcp-note{margin:0 1rem .9rem;background:var(--s);border:1px solid var(--b);border-radius:.6rem;padding:.5rem .8rem;font-size:.72rem}
.vcp-note summary{cursor:pointer;color:var(--t);font-weight:600}
.vcp-note ul{margin:.4rem 0 .4rem 1.1rem}
.vcp-note li{margin:.15rem 0}
.vcp-note li b{display:inline-block;width:1.3em;text-align:center;background:var(--up-bg);color:var(--up);border-radius:.2rem;margin-right:.3rem;font-size:.66rem}
.vcp-note p{margin:.3rem 0;line-height:1.6}
.badge{font-size:.58rem;font-weight:800;color:#0d1117;background:var(--y);border-radius:.25rem;padding:0 .3rem;letter-spacing:.04em}
.more{display:block;margin:0 auto 1.5rem;background:var(--s);color:var(--t);border:1px solid var(--b);
      border-radius:.5rem;padding:.55rem 1.4rem;font-size:.8rem;cursor:pointer}
.more:hover{border-color:var(--p)}

/* 表表示 */
.wrap{overflow-x:auto;padding:0 1rem 1rem;-webkit-overflow-scrolling:touch}
table{width:100%;border-collapse:collapse}
thead th{background:var(--s);color:var(--m);font-size:.68rem;font-weight:600;
  padding:.5rem .6rem;border-bottom:1px solid var(--b);white-space:nowrap;text-align:left}
thead th.r,td.r{text-align:right}
thead th[data-k]{cursor:pointer;user-select:none}
thead th[data-k]:hover{color:var(--t)}
thead th.sorted{color:var(--t)}
tbody tr:hover td{background:#ffffff08}
td{padding:.45rem .6rem;border-bottom:1px solid var(--b2);vertical-align:middle;white-space:nowrap}
td.tk a{font-weight:700;color:var(--p);text-decoration:none}
td.tk a:hover{text-decoration:underline}
td.nm{color:var(--m);font-size:.75rem;max-width:220px;overflow:hidden;text-overflow:ellipsis}
td.sc{font-size:.78rem}
.empty{text-align:center;padding:3rem 1rem;color:var(--m);font-size:.85rem}

/* セクターランキング */
tr.click{cursor:pointer}
tr.click:hover td{background:rgba(167,139,250,.08)}
.rk{color:var(--m);font-size:.75rem;width:2rem}
.bar{display:flex;align-items:center;gap:.5rem;justify-content:flex-end}
.bar span.t{width:90px;height:6px;background:var(--b2);border-radius:3px;flex-shrink:0;overflow:hidden}
.bar span.f{display:block;height:100%;background:var(--up);border-radius:3px}
.tkl{color:var(--m);font-size:.72rem}
.notice{font-size:.72rem;color:var(--m);padding:0 1rem .9rem}

/* 地合い */
.mk-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:.6rem;padding:0 1rem .5rem}
.mk-c{background:var(--s);border:1px solid var(--b);border-radius:.6rem;padding:.5rem .7rem}
.mk-h{display:flex;align-items:baseline;gap:.5rem;flex-wrap:wrap}
.mk-h b{font-size:.85rem}
.mk-h .px{margin-left:auto;font-weight:700}
.mk-t{display:flex;flex-wrap:wrap;gap:.25rem .7rem;margin-top:.3rem;font-size:.72rem}
.mk-t .ok{color:var(--up)}.mk-t .ng{color:var(--dn)}
.mk-s{font-size:.68rem;color:var(--m);margin-top:.15rem}
.mk-big{font-size:1.15rem;font-weight:800}
.mk-sum{font-size:.75rem;padding:0 1rem .8rem;color:var(--t)}
/* 地合いの判定（良好 / 注意 / 悪い） */
#market{scroll-margin-top:90px}
.rg{--c:var(--m);--bgc:var(--s);margin:0 1rem .7rem;border:1px solid var(--c);border-left-width:6px;border-radius:.6rem;
    background:var(--bgc);padding:.7rem .9rem;display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,1fr);gap:.4rem 1.2rem;align-items:center}
.rg-good{--c:var(--up);--bgc:rgba(34,197,94,.10)}
.rg-caution{--c:var(--y);--bgc:rgba(234,179,8,.10)}
.rg-bad{--c:var(--dn);--bgc:rgba(248,113,113,.10)}
.rg-main{display:flex;align-items:center;gap:.8rem}
.rg-i{font-size:2.2rem;line-height:1;color:var(--c);font-weight:800;width:2.6rem;text-align:center}
.rg-t{font-size:1.35rem;font-weight:800;color:var(--c)}
.rg-d{font-size:.78rem;color:var(--t);margin-top:.1rem}
.rg-c{list-style:none;font-size:.72rem;display:grid;gap:.12rem}
.rg-c .ok{color:var(--up)}.rg-c .ng{color:var(--dn)}
.rg-c .core{font-weight:700}
.rg-n{grid-column:1/-1;font-size:.64rem;color:var(--m)}
.rgb{display:inline-block;font-size:.75rem;font-weight:800;padding:.15rem .6rem;border-radius:999px;text-decoration:none;
     border:1px solid var(--c);color:var(--c);background:var(--bgc);align-self:center}
.rgb.rg-good{--c:var(--up);--bgc:rgba(34,197,94,.14)}
.rgb.rg-caution{--c:var(--y);--bgc:rgba(234,179,8,.14)}
.rgb.rg-bad{--c:var(--dn);--bgc:rgba(248,113,113,.16)}

/* セクター別 新高値数の推移（スモールマルチプル） */
.tr-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:.6rem;padding:0 1rem .8rem}
.tp{background:var(--s);border:1px solid var(--b);border-radius:.6rem;padding:.5rem .65rem .4rem;min-width:0}
.tp.hero{grid-column:1/-1}
.tp-h{display:flex;align-items:baseline;gap:.5rem;min-width:0}
.tp-n{font-size:.8rem;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tp-v{margin-left:auto;font-size:1.05rem;font-weight:800;white-space:nowrap}
.tp-v small{font-size:.7rem;font-weight:600;margin-left:.25rem}
.tp-c{position:relative;height:64px;margin:.3rem 0 .15rem;touch-action:pan-y;cursor:crosshair}
.tp.hero .tp-c{height:110px}
.tp-c svg{display:block;width:100%;height:100%;overflow:visible}
.tp-x{position:absolute;top:0;bottom:0;width:1px;background:var(--m);display:none;pointer-events:none}
.tp-d{position:absolute;width:7px;height:7px;margin:-3.5px 0 0 -3.5px;border-radius:50%;background:var(--p);
      box-shadow:0 0 0 2px var(--s);display:none;pointer-events:none}
.tp-y{position:absolute;left:0;top:-3px;font-size:.58rem;color:var(--m);background:rgba(22,27,34,.85);
      padding:0 .25rem 0 0;border-radius:0 0 .2rem 0}
.tp-f{display:flex;justify-content:space-between;font-size:.62rem;color:var(--m);gap:.4rem}
.tp-r{color:var(--t);font-weight:600}

footer{text-align:center;color:var(--m);font-size:.66rem;padding:1.5rem 1rem 2rem;border-top:1px solid var(--b)}

@media(max-width:600px){
  .hm{display:none}
  header{position:static}
  .hd{padding:.6rem .7rem .1rem}
  .hd p{font-size:.64rem}
  .kpi{grid-template-columns:repeat(2,1fr);gap:.4rem;padding:.6rem}
  .kc{padding:.35rem .6rem}
  h2{padding-top:.7rem;padding-bottom:.4rem}
  .tools{gap:.4rem}
  .tools input[type=search]{flex-basis:100%;max-width:none}
  .tools select{flex:1 1 40%}
  .legend{gap:.6rem}
  .legend .tip{display:none}
  .grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:.45rem;padding:0 .6rem 1rem}
  .card{padding:.45rem .5rem .4rem}
  .c-chg{font-size:1.05rem}
  .c-px{font-size:.75rem}
  .c-ch{height:58px}
  .c-nm{display:none}
  .kv{font-size:1.15rem}
  .tools,.legend,h2{padding-left:.6rem;padding-right:.6rem}
  .wrap{padding:0 .4rem 1rem}
  td,thead th{padding-left:.35rem;padding-right:.35rem}
  .bar span.t{width:44px}
  .count{margin-left:0;width:100%}
  .vcp-note{margin:0 .6rem .7rem}
  .c-vcp{font-size:.62rem}
  .mk-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:.45rem;padding:0 .6rem .4rem}
  .mk-c{padding:.4rem .5rem}
  .mk-h{gap:0 .4rem}
  .mk-h b{font-size:.74rem;width:100%}
  .mk-h .px{margin-left:0;font-size:.78rem}
  .mk-h .num{font-size:.72rem}
  .mk-t{gap:.1rem .5rem;font-size:.62rem;margin-top:.2rem}
  .mk-s{font-size:.6rem}
  .mk-big{font-size:1rem}
  .mk-sum{padding:0 .6rem .6rem;font-size:.7rem}
  .rg{margin:0 .6rem .6rem;grid-template-columns:1fr;padding:.6rem .7rem}
  .rg-i{font-size:1.8rem;width:2rem}
  .rg-t{font-size:1.15rem}
  .rgb{font-size:.7rem}
  .tr-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:.45rem;padding:0 .6rem .8rem}
  .tp{padding:.4rem .5rem .35rem}
  .tp-n{font-size:.72rem}
  .tp-v{font-size:.9rem}
  .tp-c{height:52px}
  .tp.hero .tp-c{height:90px}
}
"""

JS = r"""
(function(){
var D=JSON.parse(document.getElementById('stock-data').textContent);
var CFG=D.cfg, ROWS=D.rows, PAGE=CFG.page||96;
var COLS={};CFG.cols.forEach(function(c){COLS[c.k]=c;});
var st={q:'',sec:'',ind:'',thm:'',f:{},tk:null,tkl:'',sort:CFG.sort,dir:CFG.dir,view:'card',limit:PAGE};
try{var v=localStorage.getItem('view');if(v==='card'||v==='table')st.view=v;}catch(e){}

var $=function(id){return document.getElementById(id);};
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function sign(v){return (v>0?'+':'')+v.toFixed(2)+'%';}
function fmt(type,v){
  if(v==null||v==='')return '—';
  switch(type){
    case 'price':return '$'+v.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
    case 'chg':return sign(v);
    case 'rs':return v.toFixed(1);
    case 'high':return (v===0?'0.0':v.toFixed(1))+'%';
    case 'sector':return v==='Unknown'?'未取得':v;
    case 'streak':return v+'日';
    case 'pivot':return v<0?'あと'+(-v).toFixed(1)+'%':'+'+v.toFixed(1)+'%';
    case 'weeks':return v+'週';
    case 'pct0':return Math.round(v)+'%';
    case 'earn':return v===0?'今日':v+'日';
    case 'size':return v+'株';
    default:return v;
  }
}
function tone(type,v){
  if(v==null)return '';
  if(type==='chg')return v>0?'up':v<0?'dn':'mu';
  if(type==='rs')return v>=90?'rs-hi':v>=85?'rs-mid':'';
  if(type==='high')return v>=-1?'at':v>=-5?'near':'mu';
  if(type==='pivot')return v>=0&&v<=5?'at':v<0&&v>=-5?'near':'mu';
  if(type==='earn')return v<=EW?'dn':'mu';
  return '';
}

/* ── 決算までの日数（見ている日の日付から数える。過ぎた予定日は「未定」扱い）── */
var EW=CFG.er_warn||14;
function daysTo(s){if(!s)return null;var p=s.split('-'),t=new Date();
  return Math.round((Date.UTC(+p[0],+p[1]-1,+p[2])-Date.UTC(t.getFullYear(),t.getMonth(),t.getDate()))/864e5);}
function mdy(s){var p=s.split('-');return (+p[1])+'/'+(+p[2]);}
ROWS.forEach(function(r){r.ek=daysTo(r.ed);if(r.ek!=null&&r.ek<0)r.ek=null;});
function erLine(r){
  if(!('ed' in r))return '';
  if(r.ek==null)return '<div class="c-er mu">決算 未定</div>';
  var w=r.ek<=EW;
  return '<div class="c-er'+(w?' warn':' mu')+'" title="次の決算発表の予定日（'+esc(r.ed)+'）">'+(w?'⚠ ':'')+'決算 '+mdy(r.ed)
    +'（'+(r.ek===0?'今日':r.ek+'日後')+'）</div>';
}

/* ── 株数の目安（資金・リスクの設定はこの端末のブラウザだけに保存）── */
var SZ={cap:null,risk:1,max:25,sl:7.5,fx:null};
try{var z0=JSON.parse(localStorage.getItem('sizing')||'null');if(z0)for(var k0 in SZ)if(z0[k0]!=null)SZ[k0]=z0[k0];}catch(e){}
function fxr(){return SZ.fx>0?SZ.fx:(CFG.fx||null);}
function sizing(){
  var f=fxr();
  ROWS.forEach(function(r){r.sz=null;r.szi=null;
    if(!(SZ.cap>0)||!f||!(r.p>0)||!(SZ.sl>0))return;
    // VCP のピボットの手前なら「ピボットで買う」、それ以外は現在値で買う想定
    var atPv=r.vs>0&&r.pv>0&&r.p<r.pv,e=atPv?r.pv:r.p,stop=e*(1-SZ.sl/100),usd=SZ.cap/f;
    var n=Math.max(0,Math.floor(Math.min(usd*SZ.risk/100/(e-stop),usd*SZ.max/100/e)));
    r.sz=n;r.szi={e:e,pv:atPv,stop:stop,pct:n*e/usd*100,loss:n*(e-stop)*f};
  });
}
sizing();
function szLine(r){
  var z=r.szi;if(!z)return '';
  if(!r.sz)return '<div class="c-sz mu">株数の目安：資金が足りません</div>';
  return '<div class="c-sz num" title="'+(z.pv?'ピボット':'現在値')+'で買い、−'+SZ.sl+'%で損切りした場合の損失 約'
    +Math.round(z.loss).toLocaleString('ja-JP')+'円">目安 <b>'+r.sz+'株</b>（'+(z.pv?'ピボット':'現在値')+' '+fmt('price',z.e)
    +'・資金の'+Math.round(z.pct)+'%）損切り '+fmt('price',z.stop)+'</div>';
}
var TV='https://jp.tradingview.com/chart/?symbol=';

/* ── 絞り込み・並べ替え ── */
function rows(){
  var q=st.q.toUpperCase();
  var out=ROWS.filter(function(r){
    if(st.sec&&r.s!==st.sec)return false;
    if(st.ind&&r.i!==st.ind)return false;
    if(st.thm&&r.th!==st.thm)return false;
    if(st.tk&&!st.tk[r.t])return false;
    if(q&&r.t.indexOf(q)<0&&String(r.n||'').toUpperCase().indexOf(q)<0)return false;
    for(var i=0;i<CFG.filters.length;i++){
      var f=CFG.filters[i];if(!st.f[f.id])continue;
      var v=r[f.k];
      if(f.min!=null&&(v==null?!f.nullok:v<f.min))return false;
      if(f.max!=null&&(v==null||v>f.max))return false;
      if(f.flag&&!v)return false;
    }
    return true;
  });
  var k=st.sort,d=st.dir==='asc'?1:-1;
  out.sort(function(a,b){
    var x=a[k],y=b[k];
    if(x==null&&y==null)return 0;if(x==null)return 1;if(y==null)return -1;
    if(typeof x==='string')return d*x.localeCompare(y);
    return d*(x-y);
  });
  return out;
}

/* ── ミニチャート（SVG） ── */
var B32='0123456789abcdefghijklmnopqrstuv';
function dec(s){  // 2 文字 = 1 点（Python 側 chart_payload と対応）
  var a=[];for(var i=0;i<s.length;i+=2){
    a.push(s[i]==='-'?null:B32.indexOf(s[i])*32+B32.indexOf(s[i+1]));}
  return a;
}
function pts(a){
  var n=a.length,s=[];
  for(var i=0;i<n;i++){if(a[i]==null)continue;
    s.push((i/(n-1)*100).toFixed(2)+','+(38-a[i]/1023*36).toFixed(2));}
  return s;
}
/* 買った日の位置（チャートの左端からの %）。dates はチャートの日付（Python 側 chart_dates）。範囲外は null */
function buyX(ch,n,bd,dates){
  if(!bd||!dates||!dates.length||n<2)return null;
  // 銘柄の最後の日がほかより古い（データの遅れ）ときも、その日を右端として位置を合わせる
  var end=ch.e?dates.indexOf(ch.e):dates.length-1;if(end<0)end=dates.length-1;
  var start=end-(n-1),s0=Math.max(start,0);if(bd<dates[s0])return null;
  if(bd>dates[end])return 100;  // チャートの最後の日より後に買った（データがまだ無い）→ 右端
  for(var k=s0;k<=end;k++)if(dates[k]>=bd)return +((k-start)/(n-1)*100).toFixed(2);
  return null;
}
/* hd（保有銘柄）: {bd: 買った日, bp: 買値, sl: 損切り, dates} → 買った日の縦線・買値と損切りの横線 */
function spark(ch,pv,badge,hd){
  if(!ch||!ch.c)return '<div class="c-ch"></div>';
  var cv=dec(ch.c),c=pts(cv),up=cv[cv.length-1]>=cv[0];
  var col=up?'var(--up)':'var(--dn)';
  var area='M'+c[0].split(',')[0]+',40 L'+c.join(' L')+' L100,40 Z';
  var svg='<svg viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden="true">'
    +'<path d="'+area+'" fill="'+col+'" fill-opacity=".13"/>';
  if(ch.m200)svg+='<polyline points="'+pts(dec(ch.m200)).join(' ')+'" fill="none" stroke="var(--ma200)" stroke-width="1" stroke-dasharray="3 2" vector-effect="non-scaling-stroke"/>';
  if(ch.m50)svg+='<polyline points="'+pts(dec(ch.m50)).join(' ')+'" fill="none" stroke="var(--ma50)" stroke-width="1" vector-effect="non-scaling-stroke"/>';
  svg+='<polyline points="'+c.join(' ')+'" fill="none" stroke="var(--line)" stroke-width="1.3" vector-effect="non-scaling-stroke"/>';
  if(pv!=null&&ch.hi>ch.lo){  // ピボット（VCP の買いの目安）の水平線
    var py=Math.max(1,Math.min(39,38-(pv-ch.lo)/(ch.hi-ch.lo)*36)).toFixed(2);
    svg+='<line x1="0" x2="100" y1="'+py+'" y2="'+py+'" stroke="var(--pv)" stroke-width="1" stroke-dasharray="2 2" vector-effect="non-scaling-stroke"/>';}
  var mk='';
  if(hd){
    var yv=function(p){return Math.max(1,Math.min(39,38-(p-ch.lo)/(ch.hi-ch.lo)*36)).toFixed(2);};
    if(ch.hi>ch.lo){
      if(hd.sl>0)svg+='<line x1="0" x2="100" y1="'+yv(hd.sl)+'" y2="'+yv(hd.sl)+'" stroke="var(--dn)" stroke-width="1" stroke-dasharray="1.5 2" vector-effect="non-scaling-stroke"/>';
      if(hd.bp>0)svg+='<line x1="0" x2="100" y1="'+yv(hd.bp)+'" y2="'+yv(hd.bp)+'" stroke="var(--p)" stroke-width="1" stroke-dasharray="4 2" vector-effect="non-scaling-stroke"/>';
    }
    var bx=buyX(ch,cv.length,hd.bd,hd.dates);
    if(bx!=null){
      var lx=Math.min(bx,99.4);  // 右端でも線が見えるように
      svg+='<line x1="'+lx+'" x2="'+lx+'" y1="0" y2="40" stroke="var(--p)" stroke-width="1.6" vector-effect="non-scaling-stroke"/>';
      // 「買」の文字は上側に。端では内側に寄せて切れないようにする
      var tr=bx>88?'translateX(-100%)':bx<12?'none':'translateX(-50%)';
      mk='<span class="bmk" style="left:'+lx+'%;transform:'+tr+'" title="買った日 '+esc(hd.bd)+'">買</span>';
    }
  }
  svg+='</svg>';
  // RS 線バッジは左上の高値ラベルの隣（上昇銘柄は左上が空きやすい）
  return '<div class="c-ch">'+svg+'<span class="c-tl"><span class="lb num">'+fmt('price',ch.hi)+'</span>'+(badge||'')+'</span>'
    +'<span class="lb l num">'+fmt('price',ch.lo)+'</span>'+mk+'</div>';
}

/* ── 保有銘柄（保有銘柄の欄でブラウザに保存したもの）: カードに「保有中」と買った日の目印 ── */
var HOLD={},HSL=__HSL__;
function loadHold(){HOLD={};try{var a=JSON.parse(localStorage.getItem('holdings')||'[]');
  if(Array.isArray(a))a.forEach(function(h){if(h&&h.t)HOLD[h.t]=h;});}catch(e){}}
loadHold();
function holdOpt(t,dates){var h=HOLD[t];if(!h)return null;
  return {bd:h.bd,bp:h.bp,sl:h.sl>0?h.sl:h.bp*(1-HSL),dates:dates};}
window.addEventListener('holdings-changed',function(){loadHold();render();});
// 保有銘柄の欄（別のスクリプト）からも同じミニチャートを使う
window.MiniChart={spark:function(ch,hd){return spark(ch,null,'',hd);}};

function vbadge(r){
  if(!(r.vs>0)||!CFG.vcp)return '';
  var d=r.bd>0?'（'+r.bd+'日前）':'';  // 直近ブレイクは何日前か
  return '<span class="vb vs'+r.vs+'">'+esc(CFG.vcp[r.vs]+d)+'</span>';
}
function pvtxt(r){  // ブレイク後にピボットを割った銘柄は「あと◯%」ではなく下落幅で表す
  if(r.pp==null)return '—';
  return r.bd!=null&&r.pp<0?r.pp.toFixed(1)+'%':fmt('pivot',r.pp);
}
function rlbadge(r){
  return r.rll?'<span class="rlb rl2" title="RS線（株価÷S&P500）が52週新高値。株価はまだ高値更新前">RS線 先行</span>'
    :r.rlh?'<span class="rlb rl1" title="RS線（株価÷S&P500）が52週新高値">RS線 新高値</span>':'';
}
function vcpLine(r){
  if(!(r.vs>0))return '';
  var cls=r.bd!=null&&r.pp<0?'dn':tone('pivot',r.pp);
  return '<div class="c-vcp">'+vbadge(r)+'<span class="num '+cls+'" title="ピボット '+esc(fmt('price',r.pv))+'">'
    +esc(pvtxt(r))+'</span></div>';
}
var CKN=[['期','ベース期間・収縮回数'],['収','収縮が小さくなっている'],['枯','出来高の枯渇'],['深','収縮の深さ'],['出','ブレイク日の出来高']];
function checks(ck){
  if(!ck)return '—';
  return CKN.map(function(n,i){var x=ck[i];if(x==null||x==='-')return '';
    return '<i class="'+(x==='1'?'ok':'ng')+'" title="'+n[1]+(x==='1'?'：○':'：×')+'">'+n[0]+'</i>';}).join('');
}
function irbadge(r){  // 業種の順位バッジ（新高値の銘柄が無い業種は順位なし）
  if(r.ir==null)return '';
  var L=CFG.lead||20,c=r.ir<=Math.ceil(L/2)?'ir1':r.ir<=L?'ir2':'ir3';
  return '<span class="irb '+c+'" title="52週新高値の業種別ランキング '+r.ir+'位'+(r.ir<=L?'（リーダー業種）':'')+'">#'+r.ir+'</span>';
}
function thbadge(r){  // 業種より細かいテーマ（事業説明から自動分類）と、その新高値ランキングの順位
  if(!r.th)return '';
  return '<span class="thb" title="テーマ（事業説明から自動分類）'+(r.tr!=null?' ・ 新高値のテーマ別ランキング '+r.tr+'位':'')+'">'
    +(r.tr!=null?'#'+r.tr+' ':'')+esc(r.th)+'</span>';
}
function card(r){
  var foot=CFG.card.map(function(k){var c=COLS[k];
    return '<span>'+esc(c.short||c.label)+' <b class="num '+tone(c.type,r[k])+'">'+esc(fmt(c.type,r[k]))+'</b></span>';}).join('');
  return '<a class="card" href="'+TV+encodeURIComponent(r.t)+'" target="_blank" rel="noopener">'
    +'<div class="c-top"><span class="c-tk">'+esc(r.t)+'</span>'+(HOLD[r.t]?'<span class="badge hb">保有中</span>':'')+(r.new?'<span class="badge">新規</span>':r.sk>1?'<span class="c-sk num" title="トレンドテンプレートを連続で通過している日数">'+r.sk+'日連続</span>':'')
    +'<span class="c-sec" title="'+esc(r.i||'')+'">'+esc(fmt('sector',r.s))+'</span></div>'
    +'<div class="c-nm" title="'+esc(r.n||'')+'">'+esc(r.n||'')+'</div>'
    +(r.i?'<div class="c-ind">'+irbadge(r)+thbadge(r)+'<span class="in" title="'+esc(r.i)+'">'+esc(r.i)+'</span></div>':'')
    +'<div class="c-mid"><span class="c-chg num '+tone('chg',r.d)+'">'+esc(fmt('chg',r.d))+'</span>'
    +'<span class="c-px num">'+esc(fmt('price',r.p))+'</span></div>'
    +spark(r.ch,r.vs>0?r.pv:null,rlbadge(r),holdOpt(r.t,CFG.dates))+vcpLine(r)+erLine(r)+szLine(r)+'<div class="c-ft">'+foot+'</div></a>';
}

function cell(c,r){
  var v=r[c.k],cl=(c.hm?'hm ':'')+(c.num?'r num ':'');
  if(c.type==='ticker')return '<td class="tk '+cl+'"><a href="'+TV+encodeURIComponent(v)+'" target="_blank" rel="noopener">'+esc(v)+'</a>'+(r.new?' <span class="badge">新規</span>':'')+'</td>';
  if(c.type==='name')return '<td class="nm '+cl+'" title="'+esc(v)+'">'+esc(v)+'</td>';
  if(c.type==='sector')return '<td class="sc '+cl+'" title="'+esc(r.i||'')+'">'+esc(fmt('sector',v))+'</td>';
  if(c.type==='industry')return '<td class="ind '+(c.hm?'hm':'')+'" title="'+esc(r.i||'')+'">'+(irbadge(r)||'<span class="irb ir3">—</span>')+thbadge(r)+esc(r.i||'')+'</td>';
  if(c.type==='rsline')return '<td class="'+cl+'">'+(rlbadge(r)||'<span class="mu">'+esc(r.rlp==null?'—':r.rlp.toFixed(1)+'%')+'</span>')+'</td>';
  if(c.type==='vcp')return '<td class="'+cl+'">'+(vbadge(r)||'<span class="mu">—</span>')+'</td>';
  if(c.type==='checks')return '<td class="ckx '+(c.hm?'hm':'')+'">'+checks(r.ck)+'</td>';
  if(c.type==='pivot')return '<td class="'+cl+(r.vs>0?(r.bd!=null&&v<0?'dn':tone('pivot',v)):'mu')+'">'+esc(pvtxt(r))+'</td>';
  return '<td class="'+cl+tone(c.type,v)+'">'+esc(fmt(c.type,v))+'</td>';
}

function table(list){
  var h=CFG.cols.map(function(c){
    var on=st.sort===c.k,arrow=on?(st.dir==='asc'?' ▲':' ▼'):'';
    return '<th data-k="'+c.k+'" class="'+(c.hm?'hm ':'')+(c.num?'r ':'')+(on?'sorted':'')+'">'+esc(c.label)+arrow+'</th>';
  }).join('');
  var b=list.length?list.map(function(r){return '<tr>'+CFG.cols.map(function(c){return cell(c,r);}).join('')+'</tr>';}).join('')
    :'<tr><td class="empty" colspan="'+CFG.cols.length+'">条件に合う銘柄がありません</td></tr>';
  return '<div class="wrap"><table><thead><tr>'+h+'</tr></thead><tbody>'+b+'</tbody></table></div>';
}

function render(){
  var list=rows(),out=$('list-body');
  $('list-count').innerHTML=(st.tk?'<button type="button" class="kclr" id="kclr" title="絞り込みを解除">✕ '+esc(st.tkl)+'</button>':'')
    +list.length+' / '+ROWS.length+' 銘柄';
  var kc=document.querySelectorAll('.kc.tap');
  for(var j=0;j<kc.length;j++)kc[j].classList.toggle('on',!!st.tk&&kc[j].getAttribute('data-kl')===st.tkl);
  $('sec').value=st.sec;$('ind').value=st.ind;$('thm').value=st.thm;
  $('legend').style.display=st.view==='card'?'':'none';
  if(st.view==='table'){out.innerHTML=table(list);}
  else if(!list.length){out.innerHTML='<div class="empty">条件に合う銘柄がありません</div>';}
  else{
    var shown=list.slice(0,st.limit),rest=list.length-shown.length;
    out.innerHTML='<div class="grid">'+shown.map(card).join('')+'</div>'
      +(rest>0?'<button class="more" id="more">さらに表示（残り '+rest+' 銘柄）</button>':'');
  }
  var segs=document.querySelectorAll('#view button');
  for(var i=0;i<segs.length;i++)segs[i].classList.toggle('on',segs[i].getAttribute('data-v')===st.view);
  // 表ヘッダーから選んだ並び順が候補に無ければ追加してから選択
  var v=st.sort+':'+st.dir,o=$('sort');
  if(![].some.call(o.options,function(x){return x.value===v;})){
    var x=document.createElement('option');x.value=v;
    x.textContent=(COLS[st.sort]||{}).label+(st.dir==='asc'?'（昇順）':'（降順）');o.appendChild(x);}
  o.value=v;
}

/* ── ツールバー構築 ── */
if(!ROWS.some(function(r){return r.ch&&r.ch.m200;}))$('lg-m200').style.display='none';
if(!ROWS.some(function(r){return r.vs>0;}))$('lg-pv').style.display='none';
var cnt={};ROWS.forEach(function(r){cnt[r.s]=(cnt[r.s]||0)+1;});
var secs=Object.keys(cnt).sort(function(a,b){
  if(a==='Unknown')return 1;if(b==='Unknown')return -1;return cnt[b]-cnt[a];});
$('sec').innerHTML='<option value="">全セクター</option>'+secs.map(function(s){
  return '<option value="'+esc(s)+'">'+esc(fmt('sector',s))+' ('+cnt[s]+')</option>';}).join('');
// 業種メニュー: 業種の順位（強い順）→ 銘柄数の多い順。順位なし・未取得は後ろ
var icnt={},irk={};ROWS.forEach(function(r){if(!r.i)return;icnt[r.i]=(icnt[r.i]||0)+1;if(r.ir!=null)irk[r.i]=r.ir;});
var inds=Object.keys(icnt).sort(function(a,b){
  if(a==='Unknown')return 1;if(b==='Unknown')return -1;
  var x=irk[a],y=irk[b];
  if(x!=null&&y!=null)return x-y;if(x!=null)return -1;if(y!=null)return 1;return icnt[b]-icnt[a];});
$('ind').innerHTML='<option value="">全業種</option>'+inds.map(function(s){
  return '<option value="'+esc(s)+'">'+(irk[s]!=null?'#'+irk[s]+' ':'')+esc(s==='Unknown'?'未取得':s)+' ('+icnt[s]+')</option>';}).join('');
if(!inds.length)$('ind').style.display='none';
// テーマメニュー: テーマの順位（強い順）→ 銘柄数の多い順
var tcnt={},trk={};ROWS.forEach(function(r){if(!r.th)return;tcnt[r.th]=(tcnt[r.th]||0)+1;if(r.tr!=null)trk[r.th]=r.tr;});
var thms=Object.keys(tcnt).sort(function(a,b){
  var x=trk[a],y=trk[b];
  if(x!=null&&y!=null)return x-y;if(x!=null)return -1;if(y!=null)return 1;return tcnt[b]-tcnt[a];});
$('thm').innerHTML='<option value="">全テーマ</option>'+thms.map(function(s){
  return '<option value="'+esc(s)+'">'+(trk[s]!=null?'#'+trk[s]+' ':'')+esc(s)+' ('+tcnt[s]+')</option>';}).join('');
if(!thms.length)$('thm').style.display='none';
$('sort').innerHTML=CFG.sorts.map(function(s){
  return '<option value="'+s[0]+':'+s[2]+'">'+esc(s[1])+'</option>';}).join('');
$('chips').innerHTML=CFG.filters.map(function(f){
  return '<label class="chip" data-id="'+f.id+'"><input type="checkbox">'+esc(f.label)+'</label>';}).join('');

$('q').addEventListener('input',function(e){st.q=e.target.value.trim();st.limit=PAGE;render();});
$('sec').addEventListener('change',function(e){st.sec=e.target.value;st.limit=PAGE;render();});
$('ind').addEventListener('change',function(e){st.ind=e.target.value;st.limit=PAGE;render();});
$('thm').addEventListener('change',function(e){st.thm=e.target.value;st.limit=PAGE;render();});
$('sort').addEventListener('change',function(e){var p=e.target.value.split(':');st.sort=p[0];st.dir=p[1];render();});
$('chips').addEventListener('click',function(e){
  var c=e.target.closest('.chip');if(!c)return;e.preventDefault();
  var id=c.getAttribute('data-id');st.f[id]=!st.f[id];c.classList.toggle('on',st.f[id]);st.limit=PAGE;render();});
$('view').addEventListener('click',function(e){
  var b=e.target.closest('button');if(!b)return;st.view=b.getAttribute('data-v');
  try{localStorage.setItem('view',st.view);}catch(x){}render();});
$('list-body').addEventListener('click',function(e){
  if(e.target.id==='more'){st.limit+=PAGE;render();return;}
  var th=e.target.closest('th[data-k]');if(!th)return;
  var k=th.getAttribute('data-k');
  if(st.sort===k)st.dir=st.dir==='asc'?'desc':'asc';
  else{st.sort=k;st.dir=COLS[k].num&&!COLS[k].asc?'desc':'asc';}
  render();});
/* 株数の計算の設定（保有銘柄の欄の下）*/
var szf=$('sz-form');
function szSum(){var t=SZ.cap>0?'：'+(SZ.cap/10000).toLocaleString('ja-JP')+'万円・損失上限'+SZ.risk+'%・1銘柄'+SZ.max+'%まで・損切り−'+SZ.sl+'%'
  +'・ドル円 '+(fxr()||'—')+(SZ.fx>0?'':'（自動）'):'：未設定（資金を入れるとカードに株数の目安が出ます）';$('sz-sum').textContent=t;}
if(szf){
  ['cap','risk','max','sl','fx'].forEach(function(k){szf.elements[k].value=SZ[k]!=null?SZ[k]:'';});
  if(CFG.fx)szf.elements.fx.placeholder='自動: '+CFG.fx;
  szSum();
  szf.addEventListener('submit',function(e){
    e.preventDefault();var num=function(k){var v=parseFloat(szf.elements[k].value);return v>0?v:null;};
    SZ={cap:num('cap'),risk:num('risk')||1,max:num('max')||25,sl:num('sl')||7.5,fx:num('fx')};
    try{localStorage.setItem('sizing',JSON.stringify(SZ));}catch(x){alert('この端末のブラウザでは保存できませんでした');}
    sizing();szSum();$('sz').open=false;render();});
}
/* 上の数字のパネル（本日ブレイクなど）のタップ → その銘柄だけに絞り込み。もう一度タップで解除 */
function kpiPick(el){
  var l=el.getAttribute('data-kl');
  if(st.tk&&st.tkl===l){st.tk=null;st.tkl='';}
  else{
    st.tk={};el.getAttribute('data-tk').split(',').forEach(function(t){st.tk[t]=1;});st.tkl=l;
    // ほかの絞り込みは外す（パネルの数字と一覧の件数をそろえる）
    st.q=st.sec=st.ind=st.thm='';$('q').value='';st.f={};
    var cs=document.querySelectorAll('#chips .chip');for(var i=0;i<cs.length;i++)cs[i].classList.remove('on');
  }
  st.limit=PAGE;render();
  if(st.tk)$('list').scrollIntoView({behavior:'smooth',block:'start'});
}
var kps=document.querySelectorAll('.kc.tap');
for(var i=0;i<kps.length;i++){
  kps[i].addEventListener('click',function(){kpiPick(this);});
  kps[i].addEventListener('keydown',function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();kpiPick(this);}});}
$('list-count').addEventListener('click',function(e){
  if(e.target.id==='kclr'){st.tk=null;st.tkl='';st.limit=PAGE;render();}});
/* セクター / 業種 / テーマランキングの行クリック → 絞り込み */
var sel=document.querySelectorAll('tr[data-sec],tr[data-ind],tr[data-thm]');
for(var i=0;i<sel.length;i++)sel[i].addEventListener('click',function(){
  st.sec=st.ind=st.thm='';
  if(this.hasAttribute('data-thm'))st.thm=this.getAttribute('data-thm');
  else if(this.hasAttribute('data-ind'))st.ind=this.getAttribute('data-ind');
  else st.sec=this.getAttribute('data-sec');
  st.limit=PAGE;render();
  $('list').scrollIntoView({behavior:'smooth',block:'start'});});
render();
})();
"""


TREND_JS = r"""
(function(){
var T=JSON.parse(document.getElementById('trend-data').textContent);
var N=T.dates.length,LB=T.lookback,mode='own';  // 既定はセクター別（共通だと大きいセクター以外が平らになる）
try{var m=localStorage.getItem('trendScale');if(m==='own'||m==='shared')mode=m;}catch(e){}
var $=function(id){return document.getElementById(id);};
function esc(s){return String(s).replace(/[&<>"']/g,function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function md(d){return (+d.slice(4,6))+'/'+(+d.slice(6,8));}
var H=100,PT=4;  // viewBox 高さと上余白（0 は下端）
function yv(v,ymax){return PT+(1-v/ymax)*(H-PT);}
function svg(vals,ymax){
  var p=vals.map(function(v,i){return (N>1?i/(N-1)*100:0).toFixed(2)+','+yv(v,ymax).toFixed(2);}).join(' ');
  return '<svg viewBox="0 0 100 '+H+'" preserveAspectRatio="none" aria-hidden="true">'
    +'<line x1="0" x2="100" y1="'+PT+'" y2="'+PT+'" stroke="var(--b2)" stroke-width="1" vector-effect="non-scaling-stroke"/>'
    +'<line x1="0" x2="100" y1="'+H+'" y2="'+H+'" stroke="var(--b)" stroke-width="1" vector-effect="non-scaling-stroke"/>'
    +'<polygon points="0,'+H+' '+p+' 100,'+H+'" fill="var(--p)" fill-opacity=".12"/>'
    +'<polyline points="'+p+'" fill="none" stroke="var(--p)" stroke-width="2" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>'
    +'</svg>';
}
function delta(v){
  if(N<=LB)return '';
  var d=v[N-1]-v[N-1-LB],c=d>0?'up':d<0?'dn':'mu';
  return '<small class="'+c+'" title="'+LB+'日前比">'+(d>0?'+':'')+d+'</small>';
}
function panel(name,vals,ymax,hero){
  ymax=Math.max(ymax,1);
  return '<div class="tp'+(hero?' hero':'')+'" data-ymax="'+ymax+'">'
    +'<div class="tp-h"><span class="tp-n" title="'+esc(name)+'">'+esc(name)+'</span>'
    +'<span class="tp-v num">'+vals[N-1]+delta(vals)+'</span></div>'
    +'<div class="tp-c">'+svg(vals,ymax)+'<span class="tp-y num">'+ymax+'</span><div class="tp-x"></div><div class="tp-d"></div></div>'
    +'<div class="tp-f num"><span>'+md(T.dates[0])+'</span><span class="tp-r"></span><span>'+md(T.dates[N-1])+'</span></div></div>';
}
var SERIES=[];
function render(){
  var shared=0;T.sectors.forEach(function(s){shared=Math.max(shared,Math.max.apply(null,s[1]));});
  SERIES=[T.total].concat(T.sectors.map(function(s){return s[1];}));
  var h=panel('全体（新高値銘柄数）',T.total,Math.max.apply(null,T.total),true);
  h+=T.sectors.map(function(s){return panel(s[0],s[1],mode==='shared'?shared:Math.max.apply(null,s[1]),false);}).join('');
  $('tr-grid').innerHTML=h;
  var b=document.querySelectorAll('#tr-scale button');
  for(var i=0;i<b.length;i++)b[i].classList.toggle('on',b[i].getAttribute('data-v')===mode);
}
/* ホバー / タップ: その日の件数を表示 */
function show(c,e){
  var tp=c.parentNode,idx=[].indexOf.call($('tr-grid').children,tp),vals=SERIES[idx];
  var r=c.getBoundingClientRect(),i=Math.round(Math.min(Math.max((e.clientX-r.left)/r.width,0),1)*(N-1));
  var x=N>1?i/(N-1)*100:0,ymax=+tp.getAttribute('data-ymax');
  var xh=c.querySelector('.tp-x'),dot=c.querySelector('.tp-d');
  xh.style.left=x+'%';xh.style.display='block';
  dot.style.left=x+'%';dot.style.top=(yv(vals[i],ymax)/H*100)+'%';dot.style.display='block';
  tp.querySelector('.tp-r').textContent=md(T.dates[i])+'：'+vals[i]+'銘柄';
}
function hide(c){
  c.querySelector('.tp-x').style.display='none';c.querySelector('.tp-d').style.display='none';
  c.parentNode.querySelector('.tp-r').textContent='';
}
var g=$('tr-grid');
g.addEventListener('pointermove',function(e){var c=e.target.closest('.tp-c');if(c)show(c,e);});
g.addEventListener('pointerdown',function(e){var c=e.target.closest('.tp-c');if(c)show(c,e);});
g.addEventListener('pointerout',function(e){var c=e.target.closest('.tp-c');
  if(c&&!c.contains(e.relatedTarget))hide(c);});
$('tr-scale').addEventListener('click',function(e){
  var b=e.target.closest('button');if(!b)return;mode=b.getAttribute('data-v');
  try{localStorage.setItem('trendScale',mode);}catch(x){}render();});
render();
})();
"""


def trend_section(hist: dict | None, lookback: int = 5) -> str:
    """セクター別 新高値数の推移（全体 + セクターごとの小さな折れ線）。履歴が 2 日未満なら空文字"""
    if not hist or len(hist.get("dates", [])) < 2:
        return ""
    data = dict(hist, lookback=lookback)
    data = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    known = hist.get("known") or [1.0]
    note = ""
    if min(known) < 0.995:
        note = (f'<p class="notice">※ 過去分は現在のセクター情報で付け直して集計しています。'
                f'セクター未取得の銘柄は各セクターに含まれません'
                f'（判明率: 期間中の最低 {min(known):.0%}・最新 {known[-1]:.0%}）。'
                f'全体の数には含まれます。</p>')
    days = len(hist["dates"])
    return (
        '<section id="trend">'
        f'<h2>セクター別 新高値数の推移<span class="note">直近 {days} 営業日 ・ 52週高値の1%以内の銘柄数 ・ '
        f'右上の小さい数字は{lookback}日前比 ・ グラフに触れるとその日の値</span></h2>'
        '<div class="tools"><span class="seg" id="tr-scale">'
        '<button data-v="own" title="セクターごとの目盛り（小さいセクターの変化を見る）">セクター別スケール</button>'
        '<button data-v="shared" title="全セクター同じ目盛り（大きさを比較）">共通スケール</button>'
        '</span></div>'
        '<div class="tr-grid" id="tr-grid"></div>'
        f'{note}'
        f'<script type="application/json" id="trend-data">{data}</script>'
        f'<script>{TREND_JS}</script>'
        '</section>'
    )


# 地合いの判定の表示（記号 + 文言 + 色。色だけに頼らない）
REGIME_TEXT = {
    market_env.GOOD:    ("◎", "良好", "買い向きの地合い。ブレイク銘柄を積極的に検討できる"),
    market_env.CAUTION: ("△", "注意", "上昇の勢いや市場の広がりが弱い。新規買いは少なめに、損切りは早めに"),
    market_env.BAD:     ("✕", "悪い", "S&P500 が200日線の下。新規の買いは見送りを推奨"),
}


def market_badge(env: dict | None) -> str:
    """ヘッダーに常に出す小さな地合いバッジ（タップで地合いの欄へ）"""
    v = market_env.verdict(env)
    if not v:
        return ""
    icon, label, desc = REGIME_TEXT[v["level"]]
    return (f'<a class="rgb rg-{v["level"]}" href="#market" title="{html.escape(desc)}">'
            f'地合い {icon} {label}</a>')


def regime_banner(env: dict | None) -> str:
    """地合いの欄の先頭に出す大きな判定"""
    v = market_env.verdict(env)
    if not v:
        return ""
    icon, label, desc = REGIME_TEXT[v["level"]]
    items = "".join(
        f'<li class="{"ok" if ok else "ng"}{" core" if core else ""}">{"✓" if ok else "✗"} {html.escape(text)}</li>'
        for text, ok, core in v["checks"]
    )
    return (
        f'<div class="rg rg-{v["level"]}">'
        f'<div class="rg-main"><span class="rg-i" aria-hidden="true">{icon}</span>'
        f'<div><div class="rg-t">地合い：{label}</div><div class="rg-d">{html.escape(desc)}</div></div></div>'
        f'<ul class="rg-c">{items}</ul>'
        '<p class="rg-n">判定：S&amp;P500 が200日線の下なら「悪い」。200日線の上で200日線が上向き、'
        'かつ下の3項目のうち2つ以上なら「良好」。それ以外は「注意」。'
        '過去10年の検証では、S&amp;P500 が上向きの200日線より上のときのブレイクは平均 +0.7%、それ以外は −0.2%。</p>'
        '</div>'
    )


def market_html(env: dict | None, prev: dict | None = None) -> str:
    """地合い（主要指数の位置関係 + 市場の広がり）。env は market_env.compute() の結果"""
    if not env or not (env.get("indexes") or env.get("universe")):
        return ""

    def mark(ok: bool, yes: str, no: str) -> str:
        # 色だけに頼らず ✓ / ✗ と文言でも区別する
        return f'<span class="ok">✓ {yes}</span>' if ok else f'<span class="ng">✗ {no}</span>'

    cards = []
    for ix in env.get("indexes", []):
        chg = ix["chg"]
        cls = "up" if chg > 0 else "dn" if chg < 0 else "mu"
        cards.append(
            f'<div class="mk-c"><div class="mk-h"><b>{html.escape(ix["name"])}</b>'
            f'<span class="px num">{ix["price"]:,.2f}</span><span class="num {cls}">{chg:+.2f}%</span></div>'
            '<div class="mk-t">'
            + mark(ix["above50"], "50日線の上", "50日線の下")
            + mark(ix["above200"], "200日線の上", "200日線の下")
            + mark(ix["ma200_rising"], "200日線 上向き", "200日線 下向き")
            + mark(ix["ma50_gt_200"], "50日線＞200日線", "50日線＜200日線")
            + f'</div><div class="mk-s">52週高値から {ix["pct_from_high"]:.1f}%</div></div>'
        )

    nh, nl = env.get("new_highs", 0), env.get("new_lows", 0)
    net = nh - nl
    net_cls = "up" if net > 0 else "dn" if net < 0 else "mu"
    pd_txt = ""
    if prev:
        try:
            pd_net = net - (int(prev["new_highs"]) - int(prev["new_lows"]))
            pd_txt = f'（前回比 {pd_net:+d}）'
        except (KeyError, TypeError, ValueError):
            pass
    a200 = env.get("above200_pct")
    a200_txt = ""
    if a200 is not None:
        a200_txt = f'<div class="mk-s">200日線より上の銘柄: <b class="num">{a200:.0f}%</b>'
        p200 = prev.get("above200_pct") if prev else None
        if p200 is not None and pd.notna(p200):
            a200_txt += f'（前回 {float(p200):.0f}%）'
        a200_txt += '</div>'
    cards.append(
        '<div class="mk-c"><div class="mk-h"><b>市場の広がり（全米株）</b></div>'
        f'<div class="mk-s">52週新高値 <b class="num up">{nh}</b> ／ 新安値 <b class="num dn">{nl}</b></div>'
        f'<div>差 <span class="mk-big num {net_cls}">{net:+d}</span> <span class="mk-s">{pd_txt}</span></div>'
        f'{a200_txt}</div>'
    )

    return (
        '<section id="market">'
        f'<h2>地合い（市場環境）<span class="note">米国市場 {html.escape(env.get("date", ""))} 終値 ・ '
        '新高値・新安値は52週高値（安値）の1%以内</span></h2>'
        f'{regime_banner(env)}'
        f'<div class="mk-grid">{"".join(cards)}</div>'
        '</section>'
    )


KPI_TICKERS_MAX = 8   # パネルにティッカーを並べるのはこの銘柄数まで（多いときはタップで一覧）


def _kpi_html(kpis) -> str:
    """KPI パネル。(値, ラベル[, 前回比などの補足[, 該当ティッカーのリスト]])
    ティッカーのリストがあるパネルは、タップすると下の一覧がその銘柄だけに絞られる"""
    out = []
    for k in kpis:
        value, label = k[0], k[1]
        sub = k[2] if len(k) > 2 and k[2] else ""
        tks = k[3] if len(k) > 3 and k[3] else None
        head = f'<div class="kv num">{html.escape(str(value))}{sub}</div><div class="kl">{html.escape(label)}</div>'
        if not tks:
            out.append(f'<div class="kc">{head}</div>')
            continue
        shown = (" ".join(tks) if len(tks) <= KPI_TICKERS_MAX
                 else " ".join(tks[:KPI_TICKERS_MAX]) + f" 他{len(tks) - KPI_TICKERS_MAX}")
        out.append(
            f'<div class="kc tap" role="button" tabindex="0" title="タップで一覧をこの銘柄だけに絞り込む"'
            f' data-tk="{html.escape(",".join(tks))}" data-kl="{html.escape(label)}">{head}'
            f'<div class="ktk num">{html.escape(shown)}</div></div>'
        )
    return '<div class="kpi">' + "".join(out) + "</div>"


def delta_html(cur, prev) -> str:
    """KPI 横の前回比（例: +12）"""
    if prev is None:
        return ""
    d = cur - prev
    cls = "up" if d > 0 else "dn" if d < 0 else "mu"
    return f'<small class="{cls}">{d:+d}</small>'


# ── 保有銘柄（買った銘柄と損切り・利確ライン）────────────────────────
# サイトは公開されているので、保有銘柄はサーバーに置かず、見ている端末のブラウザ（localStorage）にだけ保存する。
# 株価は毎朝の実行で docs/prices.json（全銘柄の直近 1 日の終値・高値・安値）に書き出し、ブラウザで読んで判定する。
HOLD_SL, HOLD_TP, HOLD_BE = 0.075, 0.20, 0.10
EARNINGS_WARN_DAYS = 14   # 決算までこの日数以内なら警告   # 空欄のときの損切り -7.5% / 利確 +20% / 損切りを買値へ上げる目安 +10%
PRICES_FILE = "prices.json"


def _px(v: float) -> float:
    return round(float(v), 2 if v >= 1 else 4)


def prices_payload(close: dict, high: dict, low: dict, earn: dict | None = None) -> dict:
    """保有銘柄の判定用: {"date": 取引日, "p": {ティッカー: [終値, 高値, 安値, 前日比%, 50日線]}（直近 1 日）,
    "e": {ティッカー: 次の決算日}}"""
    p = {}
    for t, c in close.items():
        if c is None or len(c) < 2:
            continue
        last, prev = float(c.iloc[-1]), float(c.iloc[-2])
        if not (last > 0 and prev > 0):
            continue
        h = high.get(t)
        lo = low.get(t)
        hi = float(h.iloc[-1]) if h is not None and len(h) else last
        lw = float(lo.iloc[-1]) if lo is not None and len(lo) else last
        m50 = float(c.iloc[-50:].mean()) if len(c) >= 50 else None
        p[t] = [_px(last), _px(max(hi, last)), _px(min(lw, last)), round((last / prev - 1) * 100, 2),
                _px(m50) if m50 else None]
    # code: コードの版（GitHub Actions が渡す）。同じ日・同じ版の二重実行を省くのに使う（check_published.py）
    return {"date": market_date(close), "code": os.environ.get("CODE_SHA", ""), "p": p, "e": earn or {}}


def write_prices(close: dict, high: dict, low: dict, earn: dict | None = None,
                 path: str = os.path.join("docs", PRICES_FILE)) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(prices_payload(close, high, low, earn), fh, ensure_ascii=False, separators=(",", ":"))


CHARTS_DIR = "charts"


def write_charts(close: dict, out_dir: str = os.path.join("docs", CHARTS_DIR)) -> int:
    """保有銘柄の欄のミニチャート用に、全銘柄のチャートを頭文字ごとのファイル（charts/A.json …）に書く。
    トレンドテンプレートから外れた保有銘柄もチャートを出せるように。ブラウザは保有銘柄の頭文字の分だけ読む"""
    os.makedirs(out_dir, exist_ok=True)
    dates = chart_dates(close)
    groups: dict = {}
    for t, c in close.items():
        ch = chart_payload(c, ma200=False)
        if ch:
            groups.setdefault(t[0], {})[t] = ch
    for f in os.listdir(out_dir):          # 前回の古いファイルを消す
        if f.endswith(".json"):
            os.remove(os.path.join(out_dir, f))
    for k, g in groups.items():
        with open(os.path.join(out_dir, f"{k}.json"), "w", encoding="utf-8") as fh:
            json.dump({"dates": dates, "c": g}, fh, ensure_ascii=False, separators=(",", ":"))
    return sum(len(g) for g in groups.values())


HOLD_CSS = """
.hold{border-bottom:1px solid var(--b);padding-bottom:.7rem}
.hold h2{border-top:0}
#hold-alert:empty{display:none}
#hold-alert{margin:0 1rem .6rem;padding:.55rem .8rem;border-radius:.6rem;font-size:.82rem;font-weight:700;
  background:var(--dn-bg);border:1px solid var(--dn)}
#hold-alert div+div{margin-top:.2rem}
.hgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:.6rem;padding:0 1rem}
.hc{background:var(--s);border:1px solid var(--b);border-radius:.6rem;padding:.55rem .7rem;font-size:.78rem}
.hc.st-stop{border-color:var(--dn);background:var(--dn-bg)}
.hc.st-take{border-color:var(--up);background:var(--up-bg)}
.hc.st-be,.hc.st-near{border-color:var(--y)}
.hc.st-ma{border-color:#fb923c}
.hc .c-ch{margin:.35rem 0 .15rem}
.hc-top{display:flex;align-items:center;gap:.45rem}
.hc-top a{text-decoration:none}
.hs{font-size:.68rem;font-weight:700;border-radius:999px;padding:.05rem .5rem;border:1px solid var(--b);color:var(--m)}
.hs.st-stop{color:#fff;background:var(--dn);border-color:var(--dn)}
.hs.st-take{color:#0d1117;background:var(--up);border-color:var(--up)}
.hs.st-be,.hs.st-near{color:#0d1117;background:var(--y);border-color:var(--y)}
.hs.st-ma{color:#0d1117;background:#fb923c;border-color:#fb923c}
.hc-act{margin-left:auto;display:flex;gap:.3rem}
.hc-act button,.hold-tools button,.hf-btn button{font:inherit;font-size:.72rem;color:var(--t);background:var(--s2);
  border:1px solid var(--b);border-radius:.4rem;padding:.2rem .55rem;cursor:pointer}
.hc-px{margin-top:.3rem;font-size:.85rem}
.hc-px b{font-size:1rem}
.hc-ln{margin-top:.15rem;color:var(--t)}
.hc-ln .lb{color:var(--m)}
.hc-sub{margin-top:.15rem;color:var(--m);font-size:.7rem}
.hold-tools{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center;padding:.6rem 1rem 0;font-size:.7rem;color:var(--m)}
.hold-tools #hold-add{color:#0d1117;background:var(--p);border-color:var(--p);font-weight:700;font-size:.78rem;padding:.3rem .8rem}
.hold-empty{padding:0 1rem;font-size:.75rem;color:var(--m)}
#hold-form,#sz-form{margin:.6rem 1rem 0;padding:.7rem;background:var(--s);border:1px solid var(--p);border-radius:.6rem;
  display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:.5rem}
#hold-form[hidden]{display:none}
#hold-form label,#sz-form label{display:flex;flex-direction:column;gap:.15rem;font-size:.68rem;color:var(--m)}
#hold-form input,#sz-form input{background:var(--bg);color:var(--t);border:1px solid var(--b);border-radius:.4rem;
  padding:.4rem .5rem;font-size:16px;min-width:0}
.hf-btn{grid-column:1/-1;display:flex;gap:.5rem}
.sz{margin:.7rem 1rem 0}
.sz summary{cursor:pointer;font-size:.78rem;color:var(--t)}
.sz summary span{font-size:.7rem;margin-left:.3rem}
.sz #sz-form{margin:.5rem 0 0}
.hc-er{margin-top:.15rem;font-size:.72rem;color:var(--m)}
.hc-er.warn{color:var(--dn);font-weight:700}
.hf-btn button[type=submit]{color:#0d1117;background:var(--p);border-color:var(--p);font-weight:700;font-size:.8rem;padding:.35rem 1rem}
"""

HOLD_HTML = """
<section class="hold" id="hold">
  <h2>保有銘柄<span class="note">この端末のブラウザだけに保存（サーバーには送らず、他の人・他の端末からは見えません）</span></h2>
  <div id="hold-alert" role="alert"></div>
  <div id="hold-list"></div>
  <form id="hold-form" hidden autocomplete="off">
    <label>ティッカー<input name="t" required placeholder="例: SYRE" autocapitalize="characters" spellcheck="false"></label>
    <label>買値（$）<input name="bp" type="number" step="any" min="0" required inputmode="decimal"></label>
    <label>株数（任意）<input name="sh" type="number" step="any" min="0" inputmode="decimal"></label>
    <label>損切り（$）空欄なら買値 −7.5%<input name="sl" type="number" step="any" min="0" inputmode="decimal"></label>
    <label>利確（$）空欄なら買値 +20%<input name="tp" type="number" step="any" min="0" inputmode="decimal"></label>
    <label>買った日（米国の現地日付・任意）<input name="bd" type="date" title="日本時間の 0 時〜朝 6 時に約定した場合は、前の日の日付"></label>
    <div class="hf-btn"><button type="submit">保存</button><button type="button" id="hold-cancel">キャンセル</button></div>
  </form>
  <div class="hold-tools"><button type="button" id="hold-add">＋ 買った銘柄を追加</button><span id="hold-date"></span></div>
  <details class="sz" id="sz">
    <summary>株数の計算（資金・リスク）<span id="sz-sum" class="mu"></span></summary>
    <form id="sz-form" autocomplete="off">
      <label>資金（円）<input name="cap" type="number" step="any" min="0" inputmode="decimal" placeholder="例: 1000000"></label>
      <label>1回の損失の上限（資金の%）<input name="risk" type="number" step="any" min="0" inputmode="decimal" placeholder="1"></label>
      <label>1銘柄の上限（資金の%）<input name="max" type="number" step="any" min="0" inputmode="decimal" placeholder="25"></label>
      <label>損切り（買値から −%）<input name="sl" type="number" step="any" min="0" inputmode="decimal" placeholder="7.5"></label>
      <label>ドル円（空欄なら自動）<input name="fx" type="number" step="any" min="0" inputmode="decimal"></label>
      <div class="hf-btn"><button type="submit">保存</button></div>
    </form>
  </details>
</section>
"""

HOLD_JS = r"""
(function(){
var KEY='holdings',SL=__SL__,TP=__TP__,BE=__BE__,NEAR=0.03,EW=__EW__;
function daysTo(s){var p=s.split('-'),t=new Date();
  return Math.round((Date.UTC(+p[0],+p[1]-1,+p[2])-Date.UTC(t.getFullYear(),t.getMonth(),t.getDate()))/864e5);}
var TV='https://jp.tradingview.com/chart/?symbol=';
var $=function(id){return document.getElementById(id);};
function esc(s){return String(s).replace(/[&<>"']/g,function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function load(){try{var a=JSON.parse(localStorage.getItem(KEY)||'[]');return Array.isArray(a)?a:[];}catch(e){return [];}}
function store(a){try{localStorage.setItem(KEY,JSON.stringify(a));
  try{window.dispatchEvent(new Event('holdings-changed'));}catch(x){}return true;}
  catch(e){alert('この端末のブラウザでは保存できませんでした（プライベートモードなど）');return false;}}
var H=load(),P=null,edit=-1,CH={},CHA={};
function usd(v){return v==null?'—':'$'+(v>=1?v.toFixed(2):v.toFixed(4));}
function pct(v){return (v>0?'+':'')+v.toFixed(1)+'%';}
function cls(v){return v>0?'up':v<0?'dn':'mu';}
function lines(h){return {sl:h.sl>0?h.sl:h.bp*(1-SL),tp:h.tp>0?h.tp:h.bp*(1+TP),sa:!(h.sl>0),ta:!(h.tp>0)};}
// 判定は直近 1 日の高値・安値・終値（場中のリアルタイムではない）
function status(h,q,L){
  if(!q)return P?['na','株価データなし']:['na','読み込み中'];
  var c=q[0],hi=q[1],lo=q[2];
  if(lo<=L.sl)return ['stop','損切りライン到達'];
  if(hi>=L.tp)return ['take','利確ライン到達'];
  if(q[4]&&c<q[4])return ['ma','50日線割れ'];
  if(c>=h.bp*(1+BE)&&L.sl<h.bp)return ['be','+10%到達：損切りを買値へ'];
  if(c<=L.sl*(1+NEAR))return ['near','損切りに接近'];
  return ['ok','保有中'];
}
function card(h,i){
  var q=P&&P.p?P.p[h.t]:null,L=lines(h),s=status(h,q,L);
  var x='<div class="hc st-'+s[0]+'"><div class="hc-top"><a class="c-tk" href="'+TV+encodeURIComponent(h.t)
    +'" target="_blank" rel="noopener">'+esc(h.t)+'</a><span class="hs st-'+s[0]+'">'+esc(s[1])+'</span>'
    +'<span class="hc-act"><button type="button" data-e="'+i+'">編集</button><button type="button" data-d="'+i+'">削除</button></span></div>';
  var cf=CH[h.t[0]];
  if(cf&&cf.c&&cf.c[h.t]&&window.MiniChart)x+=window.MiniChart.spark(cf.c[h.t],{bd:h.bd,bp:h.bp,sl:L.sl,dates:cf.dates});
  if(q){
    var c=q[0],pl=(c/h.bp-1)*100,amt=h.sh>0?' （'+(c>=h.bp?'+':'−')+'$'+Math.abs((c-h.bp)*h.sh).toFixed(0)+'）':'';
    x+='<div class="hc-px num">現在 <b>'+usd(c)+'</b> <span class="'+cls(q[3])+'">'+pct(q[3])+'</span>'
      +' ・ 損益 <b class="'+cls(pl)+'">'+pct(pl)+'</b>'+amt+'</div>'
      +'<div class="hc-ln num"><span class="lb">損切り</span> '+usd(L.sl)+(L.sa?' <span class="lb">自動</span>':'')
      +' <span class="dn">'+(c<=L.sl?'（終値がライン以下）':'（あと '+pct((L.sl/c-1)*100)+'）')+'</span></div>'
      +'<div class="hc-ln num"><span class="lb">利確</span> '+usd(L.tp)+(L.ta?' <span class="lb">自動</span>':'')
      +' <span class="up">'+(c>=L.tp?'（終値がライン以上）':'（あと '+pct((L.tp/c-1)*100)+'）')+'</span></div>'
      +(q[4]?'<div class="hc-ln num"><span class="lb">50日線</span> '+usd(q[4])+' <span class="'+(c<q[4]?'dn':'mu')+'">'
        +(c<q[4]?'（終値が下回っている）':'（あと '+pct((q[4]/c-1)*100)+'）')+'</span></div>':'')
      +'<div class="hc-sub num">前日の値幅 '+usd(q[2])+' 〜 '+usd(q[1])+'</div>';
  }else{
    x+='<div class="hc-ln num"><span class="lb">損切り</span> '+usd(L.sl)+' ・ <span class="lb">利確</span> '+usd(L.tp)+'</div>';
  }
  var ed=P&&P.e?P.e[h.t]:null,ek=ed?daysTo(ed):null;
  if(ek!=null&&ek>=0)x+='<div class="hc-er num'+(ek<=EW?' warn':'')+'">'+(ek<=EW?'⚠ ':'')+'決算 '+(+ed.slice(5,7))+'/'+(+ed.slice(8,10))
    +'（'+(ek===0?'今日':ek+'日後')+'）</div>';
  x+='<div class="hc-sub num">買値 '+usd(h.bp)+(h.sh>0?' ・ '+h.sh+'株':'')+(h.bd?' ・ '+esc(h.bd)+' 買い':'')+'</div></div>';
  return [x,s[0],ek!=null&&ek>=0&&ek<=EW?ek:null];
}
function render(){
  var alerts={stop:[],take:[],ma:[],be:[],er:[]},out=H.map(function(h,i){var r=card(h,i);if(alerts[r[1]])alerts[r[1]].push(h.t);
    if(r[2]!=null)alerts.er.push(h.t+'（'+(r[2]===0?'今日':r[2]+'日後')+'）');return r[0];});
  $('hold-list').innerHTML=H.length?'<div class="hgrid">'+out.join('')+'</div>'
    :'<p class="hold-empty">買った銘柄を登録すると、損切り・利確ラインに届いたときにここで知らせます（毎朝の更新時の判定）。</p>';
  var a=[];
  if(alerts.stop.length)a.push('<div class="dn">⚠ 損切りライン到達：'+esc(alerts.stop.join('、'))+'</div>');
  if(alerts.take.length)a.push('<div class="up">✔ 利確ライン到達：'+esc(alerts.take.join('、'))+'</div>');
  if(alerts.ma.length)a.push('<div style="color:#fb923c">↓ 50日線割れ（売りの目安）：'+esc(alerts.ma.join('、'))+'</div>');
  if(alerts.be.length)a.push('<div style="color:var(--y)">↑ +10%到達（損切りを買値へ）：'+esc(alerts.be.join('、'))+'</div>');
  if(alerts.er.length)a.push('<div style="color:var(--y)">📅 決算が近い：'+esc(alerts.er.join('、'))+'</div>');
  $('hold-alert').innerHTML=a.join('');
  $('hold-date').textContent=H.length&&P&&P.date?'株価は '+P.date+' の終値（高値・安値でライン到達を判定）':'';
}
function openForm(i){
  var f=$('hold-form'),h=i>=0?H[i]:{};edit=i;f.hidden=false;
  ['t','bp','sh','sl','tp','bd'].forEach(function(k){f.elements[k].value=h[k]!=null?h[k]:'';});
  f.elements.t.focus();
}
$('hold-add').addEventListener('click',function(){openForm(-1);});
$('hold-cancel').addEventListener('click',function(){$('hold-form').hidden=true;});
$('hold-form').addEventListener('submit',function(e){
  e.preventDefault();var f=e.target,num=function(k){var v=parseFloat(f.elements[k].value);return v>0?v:null;};
  var t=f.elements.t.value.trim().toUpperCase().replace(/^\$/,'');
  if(!/^[A-Z][A-Z.\-]{0,6}$/.test(t)){alert('ティッカーを確認してください');return;}
  var h={t:t,bp:num('bp'),sh:num('sh'),sl:num('sl'),tp:num('tp'),bd:f.elements.bd.value||null};
  if(!h.bp){alert('買値を入れてください');return;}
  if(h.sl&&h.sl>=h.bp&&!confirm('損切りが買値以上です。このまま保存しますか？'))return;
  var n=H.slice();if(edit>=0)n[edit]=h;else n.push(h);
  if(!store(n))return;H=n;f.hidden=true;render();
});
$('hold-list').addEventListener('click',function(e){
  var b=e.target.closest('button');if(!b)return;
  if(b.hasAttribute('data-e'))openForm(+b.getAttribute('data-e'));
  if(b.hasAttribute('data-d')){var i=+b.getAttribute('data-d');
    if(confirm(H[i].t+' を保有銘柄から削除しますか？')){var n=H.slice();n.splice(i,1);if(store(n)){H=n;render();}}}
});
var asked=false;
function prices(){  // 全銘柄の株価（数百 KB）は保有銘柄があるときだけ読む
  if(asked||!H.length)return;asked=true;
  fetch('__PRICES__',{cache:'no-cache'}).then(function(r){return r.ok?r.json():{p:{}};})
    .then(function(d){P=d;render();}).catch(function(){P={p:{}};render();});
}
function charts(){  // 保有銘柄の頭文字のチャートだけ読む
  H.forEach(function(h){var k=h.t[0];if(CHA[k])return;CHA[k]=1;
    fetch('__CHARTS__/'+k+'.json',{cache:'no-cache'}).then(function(r){return r.ok?r.json():null;})
      .then(function(d){if(d){CH[k]=d;render();}}).catch(function(){});});
}
var _render=render;render=function(){_render();prices();charts();};
render();
})();
""".replace("__SL__", str(HOLD_SL)).replace("__EW__", str(EARNINGS_WARN_DAYS)).replace("__TP__", str(HOLD_TP)).replace("__BE__", str(HOLD_BE)) \
   .replace("__PRICES__", PRICES_FILE).replace("__CHARTS__", CHARTS_DIR)

JS = JS.replace("__HSL__", str(HOLD_SL))


# ホーム画面から開いたとき（アドレスバーなし）は再読み込みボタンがないので、
# 更新ボタンを出し、しばらくぶりに画面へ戻ったときは自動で最新を読み込む
APP_JS = """
(function(){
  var sa=(window.matchMedia&&matchMedia('(display-mode: standalone)').matches)||navigator.standalone===true;
  if(!sa)return;
  var b=document.getElementById('reload');
  b.hidden=false;
  b.addEventListener('click',function(){location.reload();});
  var t0=Date.now();
  document.addEventListener('visibilitychange',function(){
    if(document.visibilityState==='visible'&&Date.now()-t0>30*60*1000)location.reload();
  });
})();
"""


def render_page(*, page: str, title: str, run_dt: str, mkt_date: str, kpis: list,
                rows: list, cfg: dict, list_title: str, list_note: str = "",
                before_list: str = "", footer: str = "", market: str = "", badge: str = "",
                holdings: bool = False) -> str:
    on = ' class="on"'
    nav = "".join(
        f'<a href="{href}"{on if href == page else ""}>{html.escape(label)}</a>'
        for href, label in PAGES
    )
    sub = f"米国市場 {mkt_date} 終値" if mkt_date else ""
    sub = " ・ ".join(x for x in (sub, f"更新 {run_dt}", "データ: yfinance / Nasdaq") if x)
    data = json.dumps({"cfg": cfg, "rows": rows}, ensure_ascii=False, separators=(",", ":"))
    data = data.replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<meta name="theme-color" content="#161b22">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect width='16' height='16' rx='3' fill='%230d1117'/%3E%3Cpolyline points='2,12 6,8 9,10 14,3' fill='none' stroke='%2322c55e' stroke-width='2'/%3E%3C/svg%3E">
<!-- スマホのホーム画面に追加したときのアイコンと、アプリ風（アドレスバーなし）表示 -->
<link rel="manifest" href="manifest.webmanifest">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="ミネルヴィニ">
<meta name="apple-mobile-web-app-status-bar-style" content="black">
<title>{html.escape(title)}</title>
<style>{CSS}{HOLD_CSS if holdings else ""}</style>
</head>
<body>
<header>
  <div class="hd"><h1>{html.escape(title)}</h1>{badge}<p>{html.escape(sub)}</p><button type="button" id="reload" hidden aria-label="最新の結果に更新">↻ 更新</button></div>
  <nav>{nav}</nav>
</header>
<main>
{HOLD_HTML if holdings else ""}
{market}
{_kpi_html(kpis)}
{before_list}
<section id="list">
  <h2>{html.escape(list_title)}<span class="note">{html.escape(list_note)}</span></h2>
  <div class="tools">
    <input type="search" id="q" placeholder="ティッカー・会社名で検索" aria-label="検索">
    <select id="sec" aria-label="セクター"></select>
    <select id="ind" aria-label="業種"></select>
    <select id="thm" aria-label="テーマ"></select>
    <select id="sort" aria-label="並べ替え"></select>
    <span id="chips" style="display:contents"></span>
    <span class="seg" id="view"><button data-v="card">カード</button><button data-v="table">表</button></span>
    <span class="count num" id="list-count"></span>
  </div>
  <div class="legend" id="legend">
    <span><i style="background:var(--line)"></i>株価（直近6か月）</span>
    <span><i style="background:var(--ma50)"></i>50日線</span>
    <span id="lg-m200"><i style="background:repeating-linear-gradient(90deg,var(--ma200) 0 4px,transparent 4px 6px)"></i>200日線</span>
    <span id="lg-pv"><i style="background:repeating-linear-gradient(90deg,var(--pv) 0 2px,transparent 2px 4px)"></i>ピボット（VCP）</span>
    <span class="tip">カードをクリックで TradingView を開く</span>
  </div>
  <div id="list-body"></div>
</section>
</main>
<footer>{html.escape(footer)}</footer>
<script type="application/json" id="stock-data">{data}</script>
<script>{JS}</script>
<script>{APP_JS}</script>
{"<script>" + HOLD_JS + "</script>" if holdings else ""}
</body>
</html>"""
