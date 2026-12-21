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


def mini_svg(close: pd.Series | None, n: int = 32) -> str:
    """行の中に置く小さな折れ線（直近 6 か月の終値、n 点）。一覧の JS の mini() と同じ見た目"""
    if close is None or len(close) < 2:
        return ""
    y = close.dropna().iloc[-CHART_DAYS:].to_numpy("float64")
    if len(y) < 2:
        return ""
    y = [float(y[round(i * (len(y) - 1) / (n - 1))]) for i in range(n)]
    lo, sp = min(y), (max(y) - min(y)) or 1
    p = " ".join(f"{i / (n - 1) * 100:.1f},{38 - (v - lo) / sp * 36:.1f}" for i, v in enumerate(y))
    return (f'<svg class="mini" viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden="true">'
            f'<polyline points="{p}"/></svg>')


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
/* 配色「藍と金」: 深い藍の地に、金（山吹）は「選んでいるもの」と「上位の業種・点数」だけに使う。
   上昇＝緑・下落＝赤・注意＝淡い黄は意味の色なので、金とは混ぜない */
:root{
  --bg:#0e1726;--s:#14213a;--s2:#1b2c4a;--b:#35507f;--b2:#243757;
  --t:#e9eef6;--m:#a3b2cc;--p:#f2a93b;--p-bg:rgba(242,169,59,.14);--ink:#0e1726;
  --up:#4fd89b;--up-bg:rgba(79,216,155,.13);
  --dn:#ff8585;--dn-bg:rgba(255,133,133,.12);
  --y:#f0d264;--ma50:#f59e0b;--ma200:#a99cf5;--line:#e9eef6;--ln2:#c5d1e6;--pv:#7dd3ff;
  --gx:20px;   /* 画面の左右の余白 */
  --f-jp:'IBM Plex Sans JP',-apple-system,BlinkMacSystemFont,'Hiragino Sans','Yu Gothic UI',sans-serif;
  --f-num:'IBM Plex Sans Condensed','IBM Plex Sans JP',-apple-system,'Segoe UI',sans-serif
}
*{box-sizing:border-box;margin:0;padding:0}
html{-webkit-text-size-adjust:100%}
body{font-family:var(--f-jp);background:var(--bg);color:var(--t);font-size:15px;line-height:1.6;
     -webkit-font-smoothing:antialiased}
a{color:inherit}
/* 数字は幅の狭い書体で桁をそろえる（2 列のカードでも詰まらない） */
.num{font-family:var(--f-num);font-variant-numeric:tabular-nums;letter-spacing:.005em}
:focus-visible{outline:2px solid var(--p);outline-offset:2px;border-radius:4px}
@media(prefers-reduced-motion:reduce){*{transition:none!important;scroll-behavior:auto!important}}

/* ヘッダー（日付・更新）と画面の切り替え。スマホは下のタブ、PC は上のタブ */
.vh{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.hd{padding:.8rem var(--gx) 0;display:flex;flex-wrap:wrap;align-items:center;gap:.3rem .8rem}
.hd h1:not(.vh){flex:1 0 100%;font-size:1.6rem;line-height:1.35;font-weight:700}
.hd p{font-size:.85rem;color:var(--m);line-height:1.5}
.hd .rgb{order:3}
#reload{margin-left:auto;background:var(--s);color:var(--t);border:1px solid var(--b);
        border-radius:10px;min-height:44px;padding:0 .9rem;font:inherit;font-size:.87rem;cursor:pointer}
.topnav{display:none}
.botnav{position:fixed;left:0;right:0;bottom:0;z-index:40;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));
  padding:6px 12px calc(8px + env(safe-area-inset-bottom));border-top:1px solid var(--b2);background:#101c30}
.botnav a{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;min-height:52px;
  color:var(--m);font-size:.87rem;font-weight:700;text-decoration:none}
body{padding-bottom:calc(76px + env(safe-area-inset-bottom))}
/* 選んでいる画面だけを出す（PC は「今日」と「一覧」を左右に並べる） */
.botnav a[aria-current]{color:var(--p)}
@media(max-width:1199px){
  .app .v{display:none}
  .app[data-tab=today] .v-today,.app[data-tab=list] .v-list,.app[data-tab=hold] .v-hold{display:block}
  .app[data-tab=list] #hold-alert{display:none}
  main{max-width:760px!important}
  .hd{max-width:760px;margin:0 auto}
  #list,#hold{scroll-margin-top:5rem}
}
@media(min-width:1200px){
  :root{--gx:0px}
  body{padding-bottom:0}
  .botnav{display:none}
  header{position:sticky;top:0;z-index:30;background:var(--bg);border-bottom:1px solid var(--b2)}
  .hd{max-width:1424px;margin:0 auto;padding:.7rem 32px;flex-wrap:nowrap}
  .hd .rgb{order:0;margin-left:auto}
  .hd h1:not(.vh){flex:0 1 auto;font-size:1.15rem;margin-right:1rem}
  .app .hd p{margin-left:auto}
  #reload{margin-left:0}
  .topnav{display:flex;gap:4px}
  .topnav a{display:inline-flex;align-items:center;min-height:44px;padding:0 18px;border-radius:10px;font-weight:700;
    color:var(--ln2);text-decoration:none;white-space:nowrap}
  .topnav a:hover{color:var(--p)}
  .topnav a[aria-current]{background:var(--p);color:var(--ink)}
  main{padding:0 32px}
  body:not(.app) main{max-width:1164px;padding-top:1.2rem}
  .golink{display:none}
  .app main{display:grid;grid-template-columns:320px minmax(0,1fr);gap:0 44px;align-items:start}
  .app #hold-alert{grid-column:1/-1}
  .app .v-hold{display:none}
  .app[data-tab=hold] main{display:block;max-width:824px}
  .app[data-tab=hold] .v-today,.app[data-tab=hold] .v-list{display:none}
  .app[data-tab=hold] .v-hold{display:block}
}

main{max-width:1424px;margin:0 auto}
/* KPI */
/* 数字の欄は枠で囲まず、大きな数字と小さな説明を横に並べる */
.kpi{display:grid;grid-template-columns:repeat(auto-fit,minmax(100px,1fr));gap:.6rem 1rem;padding:.4rem var(--gx) 1rem}
.kc{padding:0 0 0 .7rem;border-left:1px solid var(--b)}
.kv{font-family:var(--f-num);font-size:1.7rem;font-weight:700;color:var(--t);line-height:1.15}
.kv small{font-size:.82rem;font-weight:600;margin-left:.3rem}
.kl{font-size:.82rem;color:var(--m)}
.kc.tap{cursor:pointer}
.kc.tap:hover{border-color:var(--p)}
.kc.on{border-color:var(--p);background:var(--p-bg)}
.ktk{font-size:.82rem;color:var(--t);margin-top:.2rem;line-height:1.35;word-break:break-word}
.kclr{font:inherit;font-size:.82rem;color:var(--t);background:var(--p-bg);border:1px solid var(--p);
  border-radius:999px;padding:.1rem .55rem;margin-right:.4rem;cursor:pointer}

/* 見出しは本文と同じ色・大きめ。補足は下の行に小さく */
h2{font-size:1.15rem;line-height:1.5;font-weight:700;color:var(--t);padding:1.9rem var(--gx) .3rem;
   display:flex;flex-wrap:wrap;gap:.1rem 1rem;align-items:baseline}
h2 .note{display:block;width:100%;font-weight:400;font-size:.87rem;color:var(--m);line-height:1.6}

/* 色の意味をそろえる: 緑=良い/上昇, 赤=下落, グレー=中立 */
.up{color:var(--up)}.dn{color:var(--dn)}.mu{color:var(--m)}
.at{color:var(--up);font-weight:700}.near{color:var(--up)}.bc3{color:var(--y)}
.rs-hi{color:var(--up);font-weight:700}.rs-mid{color:var(--y)}

/* 一覧の上の部分: 検索・絞り込み・並べ替え */
.ls-h{display:flex;align-items:baseline;justify-content:space-between;gap:.8rem;padding:1.2rem var(--gx) .7rem}
.ls-h h2{padding:0;font-size:1.6rem;line-height:1.35}
.count{font-size:.9rem;color:var(--m);text-align:right}
.ls-q{display:flex;flex-direction:column;gap:.25rem;padding:0 var(--gx) .75rem;font-size:.87rem;color:var(--m)}
.ls-q input,.ls-s select,.flt-b select{font-family:inherit;background:var(--s);color:var(--t);border:1px solid var(--b);
  border-radius:10px;min-width:0;min-height:44px;padding:0 .8rem;font-size:16px}
.ls-q input{min-height:48px}
.ls-f{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;padding:0 var(--gx) .75rem}
.ls-f:empty{display:none}
.chip{display:inline-flex;align-items:center;justify-content:space-between;gap:.6rem;min-height:44px;padding:0 .85rem;
  border:1px solid var(--b);border-radius:10px;background:var(--s);color:var(--t);font:inherit;font-size:.9rem;font-weight:500;
  text-align:left;cursor:pointer}
.chip .cn{font-weight:600;color:var(--m)}
.chip.on{background:var(--p);border-color:var(--p);color:var(--ink)}
.chip.on .cn{color:var(--ink)}
.ls-s{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:0 var(--gx) .5rem}
.ls-s>label{flex:1 1 300px;min-width:0;display:flex;align-items:center;gap:.6rem;font-size:.87rem;color:var(--m);white-space:nowrap}
.ls-s select{flex:1;width:0}
.flt-b select{width:100%}
.flt-sm{min-height:44px;font:inherit;font-size:.9rem;color:var(--t);cursor:pointer;
  border:1px solid var(--b);border-radius:10px;padding:0 .9rem;background:var(--s)}
.flt-sm.on{border-color:var(--p);color:var(--p)}
.flt-b{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,150px),1fr));gap:8px;flex-basis:100%;width:100%;padding:.3rem 0 .6rem}
.flt-b[hidden]{display:none}
.seg{display:inline-flex;border:1px solid var(--b);border-radius:10px;overflow:hidden;background:var(--s)}
.seg button{font-family:inherit;background:transparent;color:var(--m);border:0;min-height:42px;padding:0 1rem;font-size:.9rem;cursor:pointer}
.seg button.on{background:var(--p);color:var(--ink);font-weight:700}
.tabbar{padding:1.4rem var(--gx) 0}
.tabp h2{padding-top:.9rem}
.ls-n{padding:1rem var(--gx);font-size:.87rem;color:var(--m)}
.ls-n:empty{display:none}

/* 一覧の行: 1 銘柄 1 行。タップで詳しい内容を開く */
.lt{padding:0 var(--gx)}
.lh{display:none}
.lr{border-bottom:1px solid var(--b2)}
.lr-b{display:grid;grid-template-columns:minmax(0,1fr) 84px 84px;gap:2px 12px;align-items:center;width:100%;padding:13px 0;
  border:0;background:none;color:inherit;font:inherit;text-align:left;cursor:pointer}
.lr-n{display:flex;flex-direction:column;min-width:0}
.lr-t{display:flex;flex-wrap:wrap;align-items:baseline;gap:0 .5rem;min-width:0}
.lr-t b{font-family:var(--f-num);font-size:1.33rem;line-height:1.3}
.lr-t small{font-size:.87rem;color:var(--m);white-space:nowrap}
.lr-i{font-size:.87rem;color:var(--m);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mini{display:block;width:84px;height:34px}
.mini polyline{fill:none;stroke:var(--ln2);stroke-width:1.6;vector-effect:non-scaling-stroke}
.lr-p{display:flex;flex-direction:column;align-items:flex-end;font-weight:600;line-height:1.35}
.lr-p span:first-child{font-size:1.15rem}
.lr-g{grid-column:1/-1;font-size:.9rem}
.lx{display:none}
.tg-go{color:var(--pv)}.tg-mu{color:var(--m)}.tg-dn{color:var(--dn)}
.ld{display:flex;flex-direction:column;gap:.7rem;padding:0 0 1.2rem;font-size:.93rem}
.f4{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}
.f4 span{display:flex;flex-direction:column;align-items:center;padding:.45rem 0;border-radius:8px;background:var(--s);font-size:.87rem;color:var(--m)}
.f4 b{font-size:1.25rem;line-height:1.3;color:var(--t)}
.kv2{display:flex;flex-direction:column}
.kv2 div{display:flex;justify-content:space-between;gap:1rem;padding:.4rem 0;border-bottom:1px solid var(--b2)}
.kv2 div:last-child{border-bottom:0}
.kv2 dt{color:var(--m);flex:none}
.kv2 dd{text-align:right;font-weight:500;min-width:0}
.btn{display:inline-flex;align-items:center;justify-content:center;min-height:44px;padding:0 1rem;border:1px solid var(--b);border-radius:10px;
  background:none;color:var(--t);font:inherit;font-weight:500;text-decoration:none;cursor:pointer}
.btn:hover{border-color:var(--p)}
@media(min-width:1200px){
  .ls-t{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;align-items:end}
  .ls-f{grid-template-columns:none;grid-auto-flow:column}
  .ls-q input{min-height:44px}
  .ls-f .chip{white-space:nowrap}
  .lh,.lr-b{display:grid;grid-template-columns:var(--gt);gap:0 12px;align-items:center}
  .lh{padding:.6rem 0;border-bottom:1px solid var(--b);font-size:.87rem;color:var(--m)}
  .lh span:nth-child(n+3){text-align:right}
  .lr-b{padding:9px 0}
  .lr-b:hover{background:rgba(255,255,255,.03)}
  .mini{height:32px}
  .lr-p{display:contents}
  .lr-p span{text-align:right}
  .lr-p span:first-child{font-size:1rem}
  .lr-g,.lr-t small{display:none}
  .lx{display:block;text-align:right;font-size:.95rem;line-height:1.4}
  .ld{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:1rem 2rem;padding:.4rem 0 1.4rem;align-content:start}
  .ld .kv2{grid-row:span 5}
}

/* ティッカー（保有銘柄・監視リスト） */
.c-tk{font-family:var(--f-num);font-weight:700;color:var(--t);font-size:1.6rem;line-height:1.2;text-decoration:none}
/* 業種の順位（52週新高値の業種別ランキング）。上位ほど強調 */
.irb{flex:none;display:inline-block;font-family:var(--f-num);font-size:.82rem;font-weight:700;border-radius:3px;padding:0 .3rem;white-space:nowrap}
.ir1{background:var(--p);color:var(--ink)}
.ir2{color:var(--p);box-shadow:inset 0 0 0 1px rgba(242,169,59,.5)}
.ir3{background:var(--s2);color:var(--m)}
td.ind{font-size:.82rem;max-width:200px;overflow:hidden;text-overflow:ellipsis}
td.ind .irb{margin-right:.3rem}
.thb{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;display:inline-block;font-size:.82rem;font-weight:500;border-radius:3px;padding:0 .3rem;
  white-space:nowrap;color:var(--pv);background:rgba(92,200,255,.1)}
td.ind .thb{margin-right:.3rem}
/* チャートは作り替え前の色・文字の大きさのまま（見やすさを優先） */
.c-ch,.bc-ov,.grid,.legend{--up:#3ecf8e;--up-bg:rgba(62,207,142,.13);--dn:#ff6b6b;--dn-bg:rgba(255,107,107,.13);
  --pv:#5cc8ff;--m:#8e9fbd;--b:#283d62;--b2:#1d2e4d}
.c-ch{position:relative;height:72px;margin:.3rem 0 .25rem;border-radius:6px;overflow:hidden;
      background:linear-gradient(var(--b2),var(--b2)) 0 50%/100% 1px no-repeat}
.c-ch svg{display:block;width:100%;height:100%}
/* 上昇銘柄は左上・右下が空きやすいので、レンジ上限は左上・下限は右下に置く */
.c-ch .lb{position:absolute;font-family:var(--f-num);font-size:.6rem;color:var(--m);background:rgba(20,33,58,.8);padding:0 .2rem;border-radius:3px}
.c-ch .lb.h{top:1px;left:2px}.c-ch .lb.l{bottom:1px;right:2px}
/* VCP */
.vb{display:inline-block;font-size:.82rem;font-weight:700;border-radius:.25rem;padding:.02rem .35rem;white-space:nowrap}
.vs7{background:var(--up);color:var(--ink)}
.vs6{background:var(--up-bg);color:var(--up);border:1px solid rgba(62,207,142,.55)}
.vs5{background:rgba(92,200,255,.18);color:var(--pv);border:1px solid rgba(92,200,255,.5)}
.vs4{background:rgba(240,210,100,.15);color:var(--y)}
.vs3{background:var(--s2);color:var(--t)}
.vs2{background:var(--s2);color:var(--m)}
.vs1{background:var(--dn-bg);color:var(--dn)}
.rlb{display:inline-block;font-size:.82rem;font-weight:700;border-radius:.25rem;padding:0 .3rem;white-space:nowrap}
.rl2{background:#f472b6;color:var(--ink)}
.rl1{background:rgba(244,114,182,.16);color:#f472b6;border:1px solid rgba(244,114,182,.45)}
.c-ch .c-tl{position:absolute;top:1px;left:2px;display:flex;align-items:center;gap:3px}
.c-ch .c-tl .lb{position:static}
/* 買った日の目印 */
.c-ch .bmk{position:absolute;top:1px;font-size:.55rem;font-weight:800;color:var(--ink);
  background:var(--p);border-radius:.2rem;padding:0 .2rem;line-height:1.3}
.badge.hb{background:var(--p)}.badge.wb{background:none;color:var(--pv);box-shadow:inset 0 0 0 1px var(--pv)}
/* 拡大チャート */
.c-ch.zm{cursor:zoom-in}
.c-ch .c-zi{position:absolute;bottom:1px;left:2px;font-size:.55rem;color:var(--m);background:rgba(20,33,58,.8);
  padding:0 .25rem;border-radius:.2rem;pointer-events:none}
.bc-ov{position:fixed;inset:0;z-index:50;background:rgba(0,0,0,.65);display:flex;align-items:center;justify-content:center;padding:8px}
.bc-ov[hidden]{display:none}
.bc{background:var(--s);border:1px solid var(--b);border-radius:.7rem;width:min(980px,100%);max-height:100%;overflow:auto;
  padding:.6rem .7rem .7rem}
.bc-hd{display:flex;align-items:center;gap:.5rem;flex-wrap:wrap}
.bc-tk{font-size:1.1rem}
.bc-nm{font-size:.75rem;color:var(--m);flex:1 1 8rem;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bc-tv{font-size:.75rem;color:var(--pv)}
.bc-x{font:inherit;font-size:1rem;line-height:1;color:var(--t);background:var(--s2);border:1px solid var(--b);
  border-radius:.4rem;padding:.3rem .55rem;cursor:pointer}
.bc-inf{font-size:.74rem;color:var(--t);margin:.4rem 0 .2rem;min-height:1.3em}
.bc-cv{touch-action:none;user-select:none;-webkit-user-select:none}
.bc-svg{display:block}
.bc-g{stroke:var(--b2);stroke-width:1}
.bc-ax{font-size:10px;fill:var(--m)}
.bc-up{stroke:var(--up);fill:none}
.bc-dn{stroke:var(--dn);fill:none}
.bc-m50{fill:none;stroke:var(--ma50);stroke-width:1.4}
.bc-m200{fill:none;stroke:var(--ma200);stroke-width:1.2;stroke-dasharray:4 3}
.bc-vu{fill:var(--up);opacity:.35}.bc-vd{fill:var(--dn);opacity:.35}
.bc-vu.hv,.bc-vd.hv{opacity:.85}
.bc-va{fill:none;stroke:#94a3b8;stroke-width:1.2}
.bc-hl{stroke-width:1.2}
.bc-tg{font-size:10px;font-weight:700;fill:var(--ink)}
.bc-bd{stroke:var(--p);stroke-width:1.5}
.bc-bdt{font-size:10px;font-weight:800;fill:var(--p)}
.bc-xl{stroke:var(--t);stroke-width:1;stroke-dasharray:2 2;opacity:.7}
.bc-lg{display:flex;flex-wrap:wrap;gap:.3rem .8rem;font-size:.66rem;color:var(--m);margin-top:.35rem}
.bc-lg i{display:inline-block;width:12px;height:3px;border-radius:2px;margin-right:4px;vertical-align:middle}
/* 業績・株数の目安（一覧の詳細の中） */
.c-sz,.c-fd{font-size:.93rem;line-height:1.6}
.g3{color:var(--up);font-weight:700}.g2{color:var(--y);font-weight:700}.c-fd b.dn{color:var(--dn)}
/* 今日の注目: 1 銘柄 1 行。タップで理由と損切り */
.pk-rg{font-size:.87rem;color:var(--m);padding:0 var(--gx) .3rem}
.picks ol{list-style:none;padding:0 var(--gx)}
.pk{border-bottom:1px solid var(--b2)}
.pk>summary{list-style:none;cursor:pointer;display:grid;grid-template-columns:minmax(0,1fr) 84px 84px;gap:4px 12px;align-items:center;padding:14px 0}
.pk>summary::-webkit-details-marker{display:none}
.pk-id{display:flex;flex-direction:column;min-width:0}
.pk-t{font-family:var(--f-num);font-weight:700;font-size:1.4rem;line-height:1.25}
.pk-nm{font-size:.87rem;color:var(--m);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pk-p{display:flex;flex-direction:column;align-items:flex-end;font-weight:600;line-height:1.35}
.pk-p span:first-child{font-size:1.2rem}
.pk-f{grid-column:1/-1;display:flex;justify-content:space-between;gap:.8rem;font-size:.93rem}
.pk-sc{color:var(--p);font-weight:700;white-space:nowrap}
.pk-sc.lo{color:var(--m)}
.pk-lo{font-size:.87rem;color:var(--m);font-weight:400;margin-right:.4rem}
.pk-b{display:flex;flex-direction:column;gap:.7rem;padding:0 0 1.1rem;font-size:.93rem}
.picks>details,.vcp-note{margin:0 var(--gx);font-size:.9rem}
.picks>details p{padding:.2rem 0 1rem;line-height:1.75;color:var(--ln2)}
/* 折りたたみの行（採点のしかた・判定基準・答え合わせ・保有のメニュー） */
.fold>summary{list-style:none;cursor:pointer;display:flex;flex-wrap:wrap;align-items:center;gap:0 .6rem;min-height:52px;padding:.5rem 1.6rem .5rem 0;position:relative;
  border-bottom:1px solid var(--b2);color:var(--t);font-size:1rem;font-weight:500}
.fold>summary::-webkit-details-marker{display:none}
.fold>summary::after{content:"";position:absolute;right:.3rem;top:50%;width:.5rem;height:.5rem;margin-top:-.35rem;border:solid var(--m);border-width:0 1.8px 1.8px 0;transform:rotate(-45deg)}
.fold[open]>summary::after{transform:rotate(45deg)}
.fold>summary .mu{font-size:.87rem;font-weight:400}
.ch-n{font-size:.82rem;color:var(--m);margin-top:.3rem}
.ld .c-ch{height:130px;margin:0}
/* カード表示（作り替え前と同じ見た目） */
.legend{font-size:.68rem;color:var(--m);padding:0 var(--gx) .6rem;display:flex;gap:.9rem;flex-wrap:wrap}
.legend i{display:inline-block;width:14px;height:2px;vertical-align:middle;margin-right:.3rem}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:.6rem;padding:0 var(--gx) 1rem;font-size:14px;line-height:1.55}
.card{display:block;min-width:0;overflow:hidden;background:var(--s);border:1px solid var(--b2);border-radius:12px;
      padding:.6rem .7rem .55rem;text-decoration:none;transition:border-color .15s}
.card:hover{border-color:var(--b)}
.card .c-top{display:flex;align-items:center;gap:.4rem;min-width:0}
.card .c-tk{font-family:var(--f-num);font-weight:700;color:var(--t);font-size:1.2rem;line-height:1.1;letter-spacing:.01em}
.card .c-sec{margin-left:auto;font-size:.62rem;color:var(--m);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:55%}
.card .c-nm{font-size:.66rem;color:var(--m);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;height:1.1em}
.card .c-ind{display:flex;align-items:center;gap:.3rem;font-size:.64rem;color:var(--m);margin-top:.1rem;min-width:0}
.card .c-ind .in{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.card .irb{font-size:.64rem}.card .thb{font-size:.6rem;background:rgba(92,200,255,.1)}
.card .c-mid{display:flex;align-items:baseline;justify-content:space-between;margin-top:.1rem}
.card .c-chg{font-family:var(--f-num);font-size:1.4rem;font-weight:700;line-height:1.15}
.card .c-px{font-size:.9rem;font-weight:500;color:var(--t)}
.card .c-ft{display:flex;justify-content:space-between;font-size:.7rem;color:var(--m);gap:.4rem}
.card .c-ft b{font-weight:700}
.card .c-sk{font-size:.6rem;color:var(--m)}
.card .badge{font-size:.6rem}
.card .vb{font-size:.6rem}.card .rlb{font-size:.58rem}
.card .vs6{border-color:rgba(62,207,142,.55)}.card .vs5{background:rgba(92,200,255,.18);border-color:rgba(92,200,255,.5)}
.card .c-vcp{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:.1rem .3rem;font-size:.68rem;margin:-.05rem 0 .2rem}
.card .c-er{font-size:.66rem;margin:0 0 .15rem}
.card .c-er.warn{color:var(--dn);font-weight:700}
.card .c-sz{font-size:.66rem;color:var(--t);margin:0 0 .2rem;line-height:1.35}
.card .c-fd{font-size:.66rem;color:var(--t);margin:0 0 .15rem;line-height:1.35}
.card .c-f4{display:flex;gap:.45rem;font-size:.66rem;color:var(--m);margin:0 0 .15rem}
.card .c-f4 b{font-family:var(--f-num);font-size:.74rem}
.card .r4{color:var(--up)}.card .r3{color:var(--y)}.card .r2{color:var(--t)}.card .r1{color:var(--m)}
@media(max-width:600px){
  .legend{gap:.6rem}
  .legend .tip{display:none}
  .grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:.45rem}
  .card{padding:.5rem .55rem .45rem;border-radius:10px}
  .card .c-tk{font-size:1.08rem}
  .card .c-chg{font-size:1.2rem}
  .card .c-px{font-size:.8rem}
  .c-ch{height:58px}
  .card .c-nm{display:none}
  .card .c-vcp{font-size:.62rem}
}
.golink::after{content:"";width:.5rem;height:.5rem;border:solid var(--m);border-width:0 1.8px 1.8px 0;transform:rotate(-45deg);flex:none}
.golink{display:flex;justify-content:space-between;align-items:center;gap:1rem;margin:1.5rem var(--gx) 2rem;min-height:52px;padding:0 1rem;border:1px solid var(--b);
  border-radius:10px;text-decoration:none;font-size:1rem;color:var(--t)}
@media(min-width:1200px){
  .pk>summary{grid-template-columns:minmax(0,1fr) auto}
  .pk-c{display:none}
}
/* 今日の注目の答え合わせ */
.trk .fold{margin:0 var(--gx);font-size:.9rem}
.trk p{font-size:.82rem;line-height:1.65;margin:.45rem 0;max-width:46em}
.tk-s,.tk-d{border-collapse:collapse;font-size:.82rem;margin:.3rem 0}
.tk-s th,.tk-s td{padding:.25rem .5rem;border-bottom:1px solid var(--b2);white-space:nowrap;text-align:left}
.tk-s thead th{color:var(--m);font-weight:500;font-size:.82rem}
.tk-s .r{text-align:right}
.tk-s small{color:var(--m);font-size:.82rem}
.tk-d td{padding:.3rem .5rem .3rem 0;vertical-align:top;border-bottom:1px solid var(--b2)}
.tk-d td:first-child{color:var(--m);white-space:nowrap}
.tk-d{width:100%}
.tk-cs{display:flex;flex-wrap:wrap;gap:.15rem .8rem}
.tk-c{display:inline-flex;gap:.3rem;align-items:baseline;white-space:nowrap}
.tk-c b{font-family:var(--f-num)}
.c-sz b{color:var(--p)}
.ckx i{font-style:normal;font-size:.72rem;display:inline-block;width:1.25em;text-align:center;border-radius:.2rem;margin-right:2px}
.ckx i.ok{background:var(--up-bg);color:var(--up)}
.ckx i.ng{background:var(--b2);color:var(--m);text-decoration:line-through}
.vcp-note ul{margin:.4rem 0 .4rem 1.1rem}
.vcp-note li{margin:.15rem 0}
.vcp-note li b{display:inline-block;width:1.3em;text-align:center;background:var(--up-bg);color:var(--up);border-radius:.2rem;margin-right:.3rem;font-size:.82rem}
.vcp-note p{margin:.35rem 0;line-height:1.7;max-width:46em}
.badge{font-size:.82rem;font-weight:700;color:var(--ink);background:var(--y);border-radius:3px;padding:0 .3rem}
.more{display:block;margin:0 auto 1.5rem;font-family:inherit;background:var(--s);color:var(--t);border:1px solid var(--b);
      border-radius:8px;padding:.6rem 1.5rem;font-size:.85rem;cursor:pointer}
.more:hover{border-color:var(--p)}

/* 表表示 */
.wrap{overflow-x:auto;padding:0 var(--gx) 1rem;-webkit-overflow-scrolling:touch}
table{width:100%;border-collapse:collapse}
thead th{background:var(--bg);color:var(--m);font-size:.82rem;font-weight:500;
  padding:.5rem .6rem;border-bottom:1px solid var(--b);white-space:nowrap;text-align:left}
thead th.r,td.r{text-align:right}
thead th[data-k]{cursor:pointer;user-select:none}
thead th[data-k]:hover{color:var(--t)}
thead th.sorted{color:var(--t)}
tbody tr:hover td{background:#ffffff08}
td{padding:.45rem .6rem;border-bottom:1px solid var(--b2);vertical-align:middle;white-space:nowrap}
td.tk a{font-family:var(--f-num);font-weight:700;font-size:.95rem;color:var(--t);text-decoration:none}
td.tk a:hover{text-decoration:underline}
td.nm{color:var(--m);font-size:.82rem;max-width:220px;overflow:hidden;text-overflow:ellipsis}
td.sc{font-size:.82rem}
.empty{text-align:center;padding:3rem 1rem;color:var(--m);font-size:.85rem}

/* セクターランキング */
tr.click{cursor:pointer}
tr.click:hover td{background:rgba(242,169,59,.07)}
.rk{color:var(--m);font-size:.82rem;width:2rem}
.bar{display:flex;align-items:center;gap:.5rem;justify-content:flex-end}
.bar span.t{width:90px;height:6px;background:var(--b2);border-radius:3px;flex-shrink:0;overflow:hidden}
.bar span.f{display:block;height:100%;background:var(--up);border-radius:3px}
.tkl{color:var(--m);font-size:.82rem}
.notice{font-size:.82rem;color:var(--m);padding:0 var(--gx) .9rem}

/* 買い始めの 3 段階。行をタップすると根拠 */
.s3{list-style:none;counter-reset:s3;padding:0 var(--gx)}
.s3 li{counter-increment:s3;border-bottom:1px solid var(--b2)}
.s3 li:last-child{border-bottom:0}
.s3 summary{list-style:none;cursor:pointer;display:flex;justify-content:space-between;align-items:baseline;gap:.8rem;min-height:44px;padding:.6rem 0}
.s3 summary::-webkit-details-marker{display:none}
.s3-t::before{content:counter(s3) ". "}
.s3-h{color:var(--m);text-align:right}
.s-ok .s3-h{color:var(--up)}.s-wait .s3-h{color:var(--y)}.s-ng .s3-h{color:var(--dn)}
.s3-d{padding:0 0 .8rem;font-size:.9rem;color:var(--ln2)}
.s3-n{margin:.1rem var(--gx) 0;font-size:.87rem;color:var(--m)}
.s3-n summary{cursor:pointer;line-height:1.6}
.s3-n p{margin:.4rem 0 0;line-height:1.75;color:var(--ln2)}
/* 地合い */
.mk-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:.6rem;padding:0 var(--gx) .5rem}
.mk-c{background:var(--s);border:1px solid var(--b2);border-radius:10px;padding:.55rem .75rem}
.mk-h{display:flex;align-items:baseline;gap:.5rem;flex-wrap:wrap}
.mk-h b{font-size:.85rem}
.mk-h .px{margin-left:auto;font-weight:700}
.mk-t{display:flex;flex-wrap:wrap;gap:.25rem .7rem;margin-top:.3rem;font-size:.82rem}
.mk-t .ok{color:var(--up)}.mk-t .ng{color:var(--dn)}
.mk-s{font-size:.82rem;color:var(--m);margin-top:.15rem}
.mk-big{font-family:var(--f-num);font-size:1.2rem;font-weight:700}
/* 地合いの結論: ページを開いて最初に読む 1 行 */
#market{padding-top:.8rem}
.mk-k{padding:0 var(--gx);font-size:.9rem;color:var(--m)}
.vd{font-size:2rem;line-height:1.3;padding:.3rem var(--gx) .5rem;color:var(--c,var(--t));text-wrap:balance}
.vd.rg-good{--c:var(--up)}.vd.rg-caution{--c:var(--y)}.vd.rg-bad{--c:var(--dn)}
.vd-d{padding:0 var(--gx);font-size:1rem;line-height:1.75}
.mkd{margin:.5rem var(--gx) 0}
.mkd>summary{cursor:pointer;font-size:.9rem;color:var(--m);padding:.6rem 0}
.mkd .mk-grid,.mkd .mk-note{padding-left:0;padding-right:0}
.mkd .rg{margin-left:0;margin-right:0}
.mk-note{font-size:.82rem;color:var(--m);padding:0 var(--gx) .4rem}
.rg>.rg-c{grid-column:1/-1}
.rg{--c:var(--m);--bgc:var(--s);margin:0 1rem .7rem;border-radius:10px;
    background:var(--bgc);padding:.8rem .9rem;display:grid;gap:.5rem}
.rg-good{--c:var(--up);--bgc:rgba(62,207,142,.10)}
.rg-caution{--c:var(--y);--bgc:rgba(240,210,100,.10)}
.rg-bad{--c:var(--dn);--bgc:rgba(255,107,107,.10)}
.rg-c{list-style:none;font-size:.82rem;display:grid;gap:.12rem}
.rg-c .ok{color:var(--up)}.rg-c .ng{color:var(--dn)}
.rg-c .core{font-weight:700}
.rg-n{grid-column:1/-1;font-size:.82rem;color:var(--m)}
.rgb{display:inline-block;font-size:.82rem;font-weight:700;padding:.15rem .6rem;border-radius:999px;text-decoration:none;
     border:1px solid var(--c);color:var(--c);background:var(--bgc);align-self:center}
.rgb.rg-good{--c:var(--up);--bgc:rgba(62,207,142,.14)}
.rgb.rg-caution{--c:var(--y);--bgc:rgba(240,210,100,.14)}
.rgb.rg-bad{--c:var(--dn);--bgc:rgba(255,107,107,.16)}

/* セクター別 新高値数の推移（スモールマルチプル） */
.tr-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:.6rem;padding:0 var(--gx) .8rem}
.tp{background:var(--s);border:1px solid var(--b2);border-radius:10px;padding:.55rem .7rem .45rem;min-width:0}
.tp.hero{grid-column:1/-1}
.tp-h{display:flex;align-items:baseline;gap:.5rem;min-width:0}
.tp-n{font-size:.82rem;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tp-v{margin-left:auto;font-family:var(--f-num);font-size:1.15rem;font-weight:700;white-space:nowrap}
.tp-v small{font-size:.82rem;font-weight:600;margin-left:.25rem}
.tp-c{position:relative;height:64px;margin:.3rem 0 .15rem;touch-action:pan-y;cursor:crosshair}
.tp.hero .tp-c{height:110px}
.tp-c svg{display:block;width:100%;height:100%;overflow:visible}
.tp-x{position:absolute;top:0;bottom:0;width:1px;background:var(--m);display:none;pointer-events:none}
.tp-d{position:absolute;width:7px;height:7px;margin:-3.5px 0 0 -3.5px;border-radius:50%;background:var(--p);
      box-shadow:0 0 0 2px var(--s);display:none;pointer-events:none}
.tp-y{position:absolute;left:0;top:-3px;font-size:.72rem;color:var(--m);background:rgba(20,33,58,.85);
      padding:0 .25rem 0 0;border-radius:0 0 .2rem 0}
.tp-f{display:flex;justify-content:space-between;font-size:.82rem;color:var(--m);gap:.4rem}
.tp-r{color:var(--t);font-weight:600}

footer{text-align:center;color:var(--m);font-size:.87rem;padding:1.6rem 20px 2rem}

@media(max-width:600px){
  .hm{display:none}
  .kpi{grid-template-columns:repeat(3,minmax(0,1fr));gap:.4rem .6rem}
  td,thead th{padding-left:.35rem;padding-right:.35rem}
  .bar span.t{width:44px}
  .tr-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:.45rem}
  .tp-c{height:52px}
  .tp.hero .tp-c{height:90px}
}
"""

JS = r"""
(function(){
var D=JSON.parse(document.getElementById('stock-data').textContent);
var CFG=D.cfg, ROWS=D.rows, PAGE=CFG.page||96;
var COLS={};CFG.cols.forEach(function(c){COLS[c.k]=c;});
var st={q:'',sec:'',ind:'',thm:'',f:{},open:{},tk:null,tkl:'',sort:CFG.sort,dir:CFG.dir,view:'card',limit:PAGE};
try{var v=localStorage.getItem('view');if(v==='card'||v==='row'||v==='table')st.view=v;}catch(e){}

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
    case 'fund':return GS[v]||'—';
    case 'score':return v+'点';
    case 'basen':return v+'回目';
    case 'f4':return v+'点';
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
  if(type==='fund')return GC[v]||'';
  if(type==='score')return v>=70?'at':v>=50?'near':'mu';
  if(type==='f4')return v>=17?'at':v>=14?'near':'mu';
  if(type==='basen')return v<=2?'up':v===3?'bc3':'dn';
  return '';
}

/* ── 業績（EPS・売上の前年同期比）。fg: 3=◎ 2=○ 1=△ 0=✕、fe: EPS の伸び（直近から）、fr: 売上の伸び ── */
var GS=['✕','△','○','◎'],GC=['dn','mu','g2','g3'];
function gtxt(v){
  if(v==null)return '—';if(v==='turn')return '黒字化';if(v==='loss')return '赤字';if(v==='lossw')return '赤字拡大';
  return (v>0?'+':'')+Math.round(v);
}
function fdLine(r){
  if(!('fg' in r))return '';
  if(r.fg==null)return '<div class="c-fd mu">業績 未取得</div>';
  var e=(r.fe||[]).filter(function(x){return x!=null;}).reverse(),pc=function(v){return typeof v==='number'?'%':'';};
  var chain=e.map(gtxt).join('→')+(e.length?pc(e[e.length-1]):'');
  var tip='EPS（調整後）の前年同期比 古い期→直近：'+(e.length?e.map(function(v){return gtxt(v)+pc(v);}).join(' → '):'—')
    +'\n売上の前年同期比（直近）：'+(r.fr!=null?gtxt(r.fr)+pc(r.fr):'—')
    +'\n次の決算の予想：EPS '+(r.fee!=null?gtxt(r.fee)+'%':'—')+' ・売上 '+(r.fre!=null?gtxt(r.fre)+'%':'—')
    +'\n◎ EPS +25%以上で加速、かつ売上 +15%以上 ／ ○ どちらか ／ △ どちらも満たさない ／ ✕ 前年割れ';
  return '<div class="c-fd" title="'+esc(tip)+'">業績 <b class="'+GC[r.fg]+'">'+GS[r.fg]+'</b> EPS '+(chain||'—')
    +(r.fr!=null?' ・売上 '+gtxt(r.fr)+pc(r.fr):'')+(r.fee!=null?' <span class="mu">予 '+gtxt(r.fee)+'%</span>':'')+'</div>';
}

/* ── 4 項目ランク（トレンド・RS・業績・VCP）。f4: [トレンド, RS, 業績, VCP]（4=A 〜 1=D、null=なし）、fs: 合計（RS は 2 倍） ── */
function f4Line(r){
  if(!r.f4)return '';
  return '<div class="f4 num" title="4項目ランク（A〜D）合計 '+r.fs+' / 20点（RSは2倍）。公開データで作った代わりの指標で、Fab 5の公式の値ではありません">'
    +['トレンド','RS','業績','VCP'].map(function(n,i){var v=r.f4[i];return '<span>'+n+'<b>'+(v?'DCBA'[v-1]:'—')+'</b></span>';}).join('')+'</div>';
}

/* ── 決算までの日数（見ている日の日付から数える。過ぎた予定日は「未定」扱い）── */
var EW=CFG.er_warn||14;
function daysTo(s){if(!s)return null;var p=s.split('-'),t=new Date();
  return Math.round((Date.UTC(+p[0],+p[1]-1,+p[2])-Date.UTC(t.getFullYear(),t.getMonth(),t.getDate()))/864e5);}
function mdy(s){var p=s.split('-');return (+p[1])+'/'+(+p[2]);}
ROWS.forEach(function(r){r.ek=daysTo(r.ed);if(r.ek!=null&&r.ek<0)r.ek=null;});

/* ── 株数の目安（資金・リスクの設定はこの端末のブラウザだけに保存）── */
var SZ={cap:null,risk:1,max:25,sl:7.5,fx:null};
try{var z0=JSON.parse(localStorage.getItem('sizing')||'null');if(z0)for(var k0 in SZ)if(z0[k0]!=null)SZ[k0]=z0[k0];}catch(e){}
function fxr(){return SZ.fx>0?SZ.fx:(CFG.fx||null);}
// 自分の調子が不調なら 1 回のリスクを下げる（判定は保有銘柄の欄のスクリプトが売買の履歴から行う）
function fmul(){var f=window.SITE_FORM;return f&&f.mul>0?f.mul:1;}
function sizing(){
  var f=fxr(),rk=SZ.risk*fmul();
  ROWS.forEach(function(r){r.sz=null;r.szi=null;
    if(!(SZ.cap>0)||!f||!(r.p>0)||!(SZ.sl>0))return;
    // VCP のピボットの手前なら「ピボットで買う」、それ以外は現在値で買う想定
    var atPv=r.vs>0&&r.pv>0&&r.p<r.pv,e=atPv?r.pv:r.p,stop=e*(1-SZ.sl/100),usd=SZ.cap/f;
    var n=Math.max(0,Math.floor(Math.min(usd*rk/100/(e-stop),usd*SZ.max/100/e)));
    r.sz=n;r.szi={e:e,pv:atPv,stop:stop,pct:n*e/usd*100,loss:n*(e-stop)*f};
  });
}
sizing();
// 保有銘柄・監視リストの欄（別のスクリプト）から使う値: ドル円・地合い・一覧にある銘柄の VCP のピボット
window.SITE={fx:CFG.fx||null,regime:CFG.regime||null,
  pv:function(t){for(var i=0;i<ROWS.length;i++)if(ROWS[i].t===t)return ROWS[i].pv||null;return null;}};
function szLine(r){
  var z=r.szi;if(!z)return '';
  if(!r.sz)return '<div class="c-sz mu">株数の目安：資金が足りません</div>';
  return '<div class="c-sz num" title="'+(z.pv?'ピボット':'現在値')+'で買い、−'+SZ.sl+'%で損切りした場合の損失 約'
    +Math.round(z.loss).toLocaleString('ja-JP')+'円">目安 <b>'+r.sz+'株</b>（'+(z.pv?'ピボット':'現在値')+' '+fmt('price',z.e)
    +'・資金の'+Math.round(z.pct)+'%）損切り '+fmt('price',z.stop)+(fmul()<1?' <span class="dn">不調のため半分</span>':'')+'</div>';
}
var TV='https://jp.tradingview.com/chart/?symbol=';

/* ── 絞り込み・並べ替え ── */
function fpass(f,r){
  var v=r[f.k];
  if(f.min!=null&&(v==null?!f.nullok:v<f.min))return false;
  if(f.max!=null&&(v==null||v>f.max))return false;
  if(f.flag&&!v)return false;
  return true;
}
function rows(){
  var q=st.q.toUpperCase();
  var out=ROWS.filter(function(r){
    if(st.sec&&r.s!==st.sec)return false;
    if(st.ind&&r.i!==st.ind)return false;
    if(st.thm&&r.th!==st.thm)return false;
    if(st.tk&&!st.tk[r.t])return false;
    if(q&&r.t.indexOf(q)<0&&String(r.n||'').toUpperCase().indexOf(q)<0)return false;
    for(var i=0;i<CFG.filters.length;i++){
      var f=CFG.filters[i];if(st.f[f.id]&&!fpass(f,r))return false;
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
function spark(ch,pv,badge,hd,t){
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
  // t があればタップで拡大チャート（左下に目印）
  return '<div class="c-ch'+(t?' zm" data-t="'+esc(t)+'" title="タップで拡大チャート':'')+'">'+svg
    +'<span class="c-tl"><span class="lb num">'+fmt('price',ch.hi)+'</span>'+(badge||'')+'</span>'
    +'<span class="lb l num">'+fmt('price',ch.lo)+'</span>'+mk+(t?'<span class="c-zi" aria-hidden="true">⤢ 拡大</span>':'')+'</div>';
}

/* ── 保有銘柄（保有銘柄の欄でブラウザに保存したもの）: カードに「保有中」と買った日の目印 ── */
var HOLD={},WATCH={},HSL=__HSL__,HTP=__HTP__;
function loadHold(){HOLD={};try{var a=JSON.parse(localStorage.getItem('holdings')||'[]');
  if(Array.isArray(a))a.forEach(function(h){if(h&&h.t)HOLD[h.t]=h;});}catch(e){}
  WATCH={};try{var b=JSON.parse(localStorage.getItem('watch')||'[]');
  if(Array.isArray(b))b.forEach(function(w){if(w&&w.t)WATCH[w.t]=w;});}catch(e){}}
loadHold();
function holdOpt(t,dates){var h=HOLD[t];if(!h)return null;
  return {bd:h.bd,bp:h.bp,sl:h.sl>0?h.sl:h.bp*(1-HSL),tp:h.tp>0?h.tp:h.bp*(1+HTP),dates:dates};}
window.addEventListener('holdings-changed',function(){loadHold();render();});
window.addEventListener('watch-changed',function(){loadHold();render();});

/* ── 拡大チャート（ミニチャートをタップ）: 1 年分の高値・安値・終値の足、50日線・200日線、出来高と 50 日平均 ──
   データは ohlc/ティッカー.json（Python 側 big_chart_payload と対応）。タップした銘柄の分だけ読む */
var BC={cache:{},t:null,o:null,d:null,range:126,hist:false,sel:null};
try{var r0=+localStorage.getItem('bc-range');if(r0===63||r0===126||r0===252)BC.range=r0;}catch(e){}
function decN(s,w){var a=[];for(var i=0;i<s.length;i+=w){
  if(s[i]==='-'){a.push(null);continue;}var n=0;for(var k=0;k<w;k++)n=n*32+B32.indexOf(s[i+k]);a.push(n);}return a;}
function bcDecode(j){
  var sp=(j.hi-j.lo)||1,P3=function(s){return decN(s,3).map(function(x){return x==null?null:j.lo+x/32767*sp;});};
  var P2=function(s){return s?decN(s,2).map(function(x){return x==null?null:j.lo+x/1023*sp;}):null;};
  var V3=function(s){return decN(s,3).map(function(x){return x==null?null:x/32767*j.vx;});};
  var d=[j.d0],t=Date.parse(j.d0+'T00:00:00Z');
  decN(j.dd,2).forEach(function(g){t+=g*864e5;d.push(new Date(t).toISOString().slice(0,10));});
  return {d:d,h:P3(j.h),l:P3(j.l),c:P3(j.c),m50:P2(j.m50),m200:P2(j.m200),v:V3(j.v),va:V3(j.va)};
}
function vfmt(v){return v==null?'—':v>=1e9?(v/1e9).toFixed(2)+'B':v>=1e6?(v/1e6).toFixed(2)+'M':v>=1e3?Math.round(v/1e3)+'K':String(Math.round(v));}
function px(v){return v==null?'—':'$'+(v>=1000?v.toFixed(0):v>=1?v.toFixed(2):v.toFixed(4));}
function bcEl(){
  var ov=$('bc-ov');if(ov)return ov;
  ov=document.createElement('div');ov.id='bc-ov';ov.className='bc-ov';ov.hidden=true;
  ov.innerHTML='<div class="bc" role="dialog" aria-modal="true" aria-labelledby="bc-t">'
    +'<div class="bc-hd"><b id="bc-t" class="bc-tk"></b><span id="bc-n" class="bc-nm"></span>'
    +'<span class="seg bc-rg" id="bc-rg"><button data-r="63">3か月</button><button data-r="126">6か月</button><button data-r="252">1年</button></span>'
    +'<a id="bc-tv" class="bc-tv" target="_blank" rel="noopener">TradingView</a>'
    +'<button type="button" class="bc-x" id="bc-x" aria-label="閉じる">✕</button></div>'
    +'<div class="bc-inf num" id="bc-inf"></div><div class="bc-cv" id="bc-cv"></div>'
    +'<div class="bc-lg" id="bc-lg"></div></div>';
  document.body.appendChild(ov);
  ov.addEventListener('click',function(e){
    if(e.target===ov||e.target.id==='bc-x'){bcClose();return;}
    var b=e.target.closest('#bc-rg button');
    if(b){BC.range=+b.getAttribute('data-r');BC.sel=null;try{localStorage.setItem('bc-range',BC.range);}catch(x){}bcDraw();}
  });
  document.addEventListener('keydown',function(e){if(e.key==='Escape'&&!ov.hidden)bcClose();});
  window.addEventListener('resize',function(){if(!ov.hidden)bcDraw();});
  window.addEventListener('popstate',function(){if(BC.hist){BC.hist=false;bcHide();}});
  var cv=$('bc-cv');
  function pick(e){if(!BC.geo)return;var r=cv.getBoundingClientRect(),g=BC.geo;
    var i=g.s+Math.floor((e.clientX-r.left)/g.cw*g.n);BC.sel=Math.max(g.s,Math.min(g.s+g.n-1,i));bcCross();}
  cv.addEventListener('pointerdown',pick);cv.addEventListener('pointermove',pick);
  return ov;
}
function bcHide(){var ov=$('bc-ov');if(ov)ov.hidden=true;document.body.style.overflow='';}
function bcClose(){bcHide();if(BC.hist){BC.hist=false;history.back();}}
function bigChart(t,o){
  var ov=bcEl();BC.t=t;BC.o=o||{};BC.d=null;BC.sel=null;
  $('bc-t').textContent=t;$('bc-n').textContent=BC.o.name||'';$('bc-tv').href=TV+encodeURIComponent(t);
  $('bc-inf').textContent='読み込み中…';$('bc-cv').innerHTML='';$('bc-lg').innerHTML='';
  ov.hidden=false;document.body.style.overflow='hidden';
  if(!BC.hist){try{history.pushState({bc:1},'');BC.hist=true;}catch(e){}}
  var done=function(j){if(BC.t!==t)return;if(!j){$('bc-inf').textContent='チャートのデータがありません';return;}
    BC.d=bcDecode(j);bcDraw();};
  if(BC.cache[t])return done(BC.cache[t]);
  fetch('__OHLC__/'+encodeURIComponent(t)+'.json',{cache:'no-cache'}).then(function(r){return r.ok?r.json():null;})
    .then(function(j){if(j)BC.cache[t]=j;done(j);}).catch(function(){done(null);});
}
function bcCross(){
  var D=BC.d,g=BC.geo;if(!D||!g)return;var i=BC.sel==null?D.c.length-1:BC.sel;
  var ln=$('bc-xl');if(ln){var x=g.x(i).toFixed(1);ln.setAttribute('x1',x);ln.setAttribute('x2',x);ln.style.display=BC.sel==null?'none':'';}
  var ch=i>0&&D.c[i-1]?(D.c[i]/D.c[i-1]-1)*100:null,vr=D.va[i]?D.v[i]/D.va[i]*100:null;
  $('bc-inf').innerHTML=esc(D.d[i].replace(/-/g,'/'))+' 終値 <b>'+px(D.c[i])+'</b>'
    +(ch!=null?' <span class="'+(ch>=0?'up':'dn')+'">'+(ch>=0?'+':'')+ch.toFixed(2)+'%</span>':'')
    +' ・ 高 '+px(D.h[i])+' 安 '+px(D.l[i])+' ・ 出来高 '+vfmt(D.v[i])
    +(vr!=null?' <span class="'+(vr>=150?'up':'mu')+'">（50日平均の'+Math.round(vr)+'%）</span>':'');
}
function bcDraw(){
  var D=BC.d,cv=$('bc-cv');if(!D)return;
  var rg=document.querySelectorAll('#bc-rg button');
  for(var q=0;q<rg.length;q++)rg[q].classList.toggle('on',+rg[q].getAttribute('data-r')===BC.range);
  var o=BC.o,N=D.c.length,n=Math.min(BC.range,N),s=N-n;
  var W=Math.max(280,cv.clientWidth),AX=50,cw=W-AX,PH=Math.round(Math.min(340,Math.max(200,window.innerHeight*.45))),
      GAP=6,VH=Math.round(PH*.28),XH=16,H=PH+GAP+VH+XH,T=14;
  var lo=Infinity,hi=-Infinity,i,k;
  for(i=s;i<N;i++){[D.h[i],D.l[i],D.m50&&D.m50[i]].forEach(function(v){if(v!=null){if(v<lo)lo=v;if(v>hi)hi=v;}});}
  // 200日線は離れていると足がつぶれるので、値幅の 35% までしか広げない（はみ出た部分は切る）
  if(D.m200){var r35=(hi-lo)*.35,a2=Infinity,b2=-Infinity;for(i=s;i<N;i++){var m2=D.m200[i];if(m2!=null){if(m2<a2)a2=m2;if(m2>b2)b2=m2;}}
    if(a2<lo)lo=Math.max(a2,lo-r35);if(b2>hi)hi=Math.min(b2,hi+r35);}
  // ピボット・買値・損切りは必ず入れる。利確は遠すぎなければ入れる
  var H_=[];
  if(o.pv>0)H_.push(['ピボット',o.pv,'var(--pv)','2 3']);
  if(o.tp>0)H_.push(['利確',o.tp,'var(--up)','1.5 2.5']);
  if(o.bp>0)H_.push(['買',o.bp,'var(--p)','5 3']);
  if(o.sl>0)H_.push(['損切',o.sl,'var(--dn)','1.5 2.5']);
  H_.forEach(function(L){if(L[0]==='利確'&&L[1]>hi*1.25)return;if(L[1]<lo)lo=L[1];if(L[1]>hi)hi=L[1];});
  var pad=(hi-lo)*.04||hi*.02||1;lo-=pad;hi+=pad;
  var x=function(j){return (j-s+.5)/n*cw;},y=function(p){return T+(hi-p)/(hi-lo)*(PH-T-2);};
  BC.geo={s:s,n:n,cw:cw,x:x};
  var bw=cw/n,sw=Math.max(1,Math.min(bw*.55,4)).toFixed(2),out=[];
  out.push('<svg width="'+W+'" height="'+H+'" viewBox="0 0 '+W+' '+H+'" class="bc-svg" aria-label="'+esc(BC.t)+' のチャート">'
    +'<clipPath id="bc-clip"><rect x="0" y="0" width="'+cw+'" height="'+PH+'"/></clipPath>');
  // 価格の目盛り（右側）と横の補助線
  var step=Math.pow(10,Math.floor(Math.log10((hi-lo)/4))),m=(hi-lo)/4/step;step*=m>5?10:m>2?5:m>1?2:1;
  for(var p=Math.ceil(lo/step)*step;p<=hi;p+=step){var yy=y(p).toFixed(1);
    out.push('<line x1="0" x2="'+cw+'" y1="'+yy+'" y2="'+yy+'" class="bc-g"/><text x="'+(cw+4)+'" y="'+yy+'" class="bc-ax" dy=".35em">'+px(p)+'</text>');}
  // 月の区切り（縦の補助線と、下に「◯月」）
  for(i=s+1;i<N;i++){if(D.d[i].slice(5,7)!==D.d[i-1].slice(5,7)){var xx=(x(i)-bw/2).toFixed(1),mo=+D.d[i].slice(5,7);
    out.push('<line x1="'+xx+'" x2="'+xx+'" y1="'+T+'" y2="'+(PH+GAP+VH)+'" class="bc-g"/>'
      +'<text x="'+xx+'" y="'+(H-4)+'" class="bc-ax" text-anchor="middle">'+(mo===1?D.d[i].slice(0,4)+'/1':mo+'月')+'</text>');}}
  // 移動平均
  var poly=function(a,cls){if(!a)return;var pt=[];for(var j=s;j<N;j++)if(a[j]!=null)pt.push(x(j).toFixed(1)+','+y(a[j]).toFixed(1));
    if(pt.length>1)out.push('<polyline points="'+pt.join(' ')+'" class="'+cls+'" clip-path="url(#bc-clip)"/>');};
  poly(D.m200,'bc-m200');poly(D.m50,'bc-m50');
  // 足（高値〜安値の縦線と、右に終値の横線。前日より上げた日は緑、下げた日は赤）
  var up=[],dn=[];
  for(i=s;i<N;i++){if(D.c[i]==null)continue;var xi=x(i),u=i===0||D.c[i-1]==null||D.c[i]>=D.c[i-1];
    var seg='M'+xi.toFixed(1)+','+y(D.h[i]).toFixed(1)+'V'+y(D.l[i]).toFixed(1)
      +(bw>=3?'M'+xi.toFixed(1)+','+y(D.c[i]).toFixed(1)+'h'+(bw*.45).toFixed(1):'');
    (u?up:dn).push(seg);}
  out.push('<path d="'+up.join('')+'" class="bc-up" stroke-width="'+sw+'"/><path d="'+dn.join('')+'" class="bc-dn" stroke-width="'+sw+'"/>');
  // 出来高（50 日平均を超えた日は濃く）と 50 日平均の線
  var vmax=0;for(i=s;i<N;i++)if(D.v[i]>vmax)vmax=D.v[i];vmax=vmax||1;
  var vy=function(v){return PH+GAP+VH-v/vmax*VH;},vb=Math.max(1,bw*.7);
  for(i=s;i<N;i++){if(!D.v[i])continue;var u2=i===0||D.c[i]>=D.c[i-1],hiV=D.va[i]&&D.v[i]>=D.va[i];
    out.push('<rect x="'+(x(i)-vb/2).toFixed(1)+'" y="'+vy(D.v[i]).toFixed(1)+'" width="'+vb.toFixed(1)+'" height="'+(PH+GAP+VH-vy(D.v[i])).toFixed(1)
      +'" class="'+(u2?'bc-vu':'bc-vd')+(hiV?' hv':'')+'"/>');}
  var vp=[];for(i=s;i<N;i++)if(D.va[i]!=null)vp.push(x(i).toFixed(1)+','+vy(D.va[i]).toFixed(1));
  if(vp.length>1)out.push('<polyline points="'+vp.join(' ')+'" class="bc-va"/>');
  out.push('<text x="'+(cw+4)+'" y="'+(PH+GAP+10)+'" class="bc-ax">'+vfmt(vmax)+'</text>');
  // 買った日の縦線
  if(o.bd){var bi=-1;for(i=0;i<N;i++)if(D.d[i]>=o.bd){bi=i;break;}if(bi<0&&o.bd>D.d[N-1])bi=N-1;
    if(bi>=s){var bx=x(bi).toFixed(1);out.push('<line x1="'+bx+'" x2="'+bx+'" y1="'+T+'" y2="'+PH+'" class="bc-bd"/>'
      +'<text x="'+bx+'" y="10" class="bc-bdt" text-anchor="middle">買 '+(+o.bd.slice(5,7))+'/'+(+o.bd.slice(8,10))+'</text>');}}
  // 横線（ピボット・買値・損切り・利確）。値札は左端（右側の直近の足を隠さない）、重ならないようにずらす
  var tags=[];
  H_.forEach(function(L){if(L[1]<lo||L[1]>hi)return;var yy=y(L[1]);
    out.push('<line x1="0" x2="'+cw+'" y1="'+yy.toFixed(1)+'" y2="'+yy.toFixed(1)+'" stroke="'+L[2]+'" stroke-dasharray="'+L[3]+'" class="bc-hl"/>');
    tags.push({y:yy,t:L[0]+' '+px(L[1]),c:L[2]});});
  tags.sort(function(a,b){return a.y-b.y;});
  for(k=1;k<tags.length;k++)if(tags[k].y-tags[k-1].y<15)tags[k].y=tags[k-1].y+15;
  tags.push({y:y(D.c[N-1]),t:px(D.c[N-1]),c:'var(--line)',last:1});   // 最後の終値は右の目盛りの位置に
  tags.forEach(function(g){var w=g.t.replace(/[^\x00-\x7f]/g,'xx').length*5.6+8,tx=g.last?cw+1:2;
    out.push('<rect x="'+tx.toFixed(1)+'" y="'+(g.y-7).toFixed(1)+'" width="'+w.toFixed(1)+'" height="14" rx="3" fill="'+g.c+'"/>'
      +'<text x="'+(tx+4).toFixed(1)+'" y="'+g.y.toFixed(1)+'" dy=".35em" class="bc-tg">'+esc(g.t)+'</text>');});
  out.push('<line id="bc-xl" x1="0" x2="0" y1="'+T+'" y2="'+(PH+GAP+VH)+'" class="bc-xl" style="display:none"/></svg>');
  cv.innerHTML=out.join('');
  var lg=[['var(--up)','上げた日の足'],['var(--dn)','下げた日の足'],['var(--ma50)','50日線'],['var(--ma200)','200日線（点線）'],['#94a3b8','出来高の50日平均']];
  H_.forEach(function(L){lg.push([L[2],L[0]==='損切'?'損切り':L[0]==='買'?'買値':L[0]]);});
  $('bc-lg').innerHTML=lg.map(function(z){return '<span><i style="background:'+z[0]+'"></i>'+esc(z[1])+'</span>';}).join('')
    +'<span class="mu">チャートをなぞるとその日の値・出来高が出ます。出来高が50日平均を超えた日は濃い色</span>';
  bcCross();
}
// 保有銘柄の欄（別のスクリプト）からも同じミニチャート・拡大チャートを使う
window.MiniChart={spark:function(ch,hd,t){return spark(ch,null,'',hd,t);},big:bigChart};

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
/* 買い場のひとこと。[色, 長い文（スマホの行と詳細）, 短い文（PC の列）]。VCP の形が無い銘柄は null */
function tagOf(r){
  if(!(r.vs>0)||!CFG.vcp)return null;
  var bad=r.bd!=null&&r.pp<0,near=r.vs===5,lab=CFG.vcp[r.vs]+(r.bd>0?'（'+r.bd+'日前）':'');
  return [bad?'dn':r.vs>=5?'go':'mu',
    lab+(near?'：'+fmt('price',r.pv)+' まで':'：買値の目安から ')+pvtxt(r),
    near?pvtxt(r):CFG.vcp[r.vs]];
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
/* ── カード表示（作り替え前と同じ）── */
function cardF4(r){
  if(!r.f4)return '';
  return '<div class="c-f4 num" title="4項目ランク（A〜D）合計 '+r.fs+' / 20点（RSは2倍）。公開データで作った代わりの指標で、Fab 5の公式の値ではありません">'
    +['トレンド','RS','業績','VCP'].map(function(n,i){var v=r.f4[i];
      return '<span>'+n+' <b class="r'+(v||1)+'">'+(v?'DCBA'[v-1]:'—')+'</b></span>';}).join('')+'</div>';
}
function erLine(r){
  if(!('ed' in r))return '';
  if(r.ek==null)return '<div class="c-er mu">決算 未定</div>';
  var w=r.ek<=EW;
  return '<div class="c-er'+(w?' warn':' mu')+'" title="次の決算発表の予定日（'+esc(r.ed)+'）">'+(w?'⚠ ':'')+'決算 '+mdy(r.ed)
    +'（'+(r.ek===0?'今日':r.ek+'日後')+'）</div>';
}
function vcpLine(r){
  if(!(r.vs>0))return '';
  var cls=r.bd!=null&&r.pp<0?'dn':tone('pivot',r.pp);
  return '<div class="c-vcp">'+vbadge(r)+'<span class="num '+cls+'" title="ピボット '+esc(fmt('price',r.pv))+'">'
    +esc(pvtxt(r))+'</span></div>';
}
function card(r){
  var foot=(CFG.card||[]).filter(function(k){return k!=='bc'||r.bc!=null;}).map(function(k){var c=COLS[k];
    return '<span>'+esc(c.short||c.label)+' <b class="num '+tone(c.type,r[k])+'">'+esc(fmt(c.type,r[k]))+'</b></span>';}).join('');
  return '<a class="card" href="'+TV+encodeURIComponent(r.t)+'" target="_blank" rel="noopener">'
    +'<div class="c-top"><span class="c-tk">'+esc(r.t)+'</span>'+(HOLD[r.t]?'<span class="badge hb">保有中</span>':WATCH[r.t]?'<span class="badge wb">監視中</span>':'')+(r.new?'<span class="badge">新規</span>':r.sk>1?'<span class="c-sk num" title="トレンドテンプレートを連続で通過している日数">'+r.sk+'日連続</span>':'')
    +'<span class="c-sec" title="'+esc(r.i||'')+'">'+esc(fmt('sector',r.s))+'</span></div>'
    +'<div class="c-nm" title="'+esc(r.n||'')+'">'+esc(r.n||'')+'</div>'
    +(r.i?'<div class="c-ind">'+irbadge(r)+thbadge(r)+'<span class="in" title="'+esc(r.i)+'">'+esc(r.i)+'</span></div>':'')
    +'<div class="c-mid"><span class="c-chg num '+tone('chg',r.d)+'">'+esc(fmt('chg',r.d))+'</span>'
    +'<span class="c-px num">'+esc(fmt('price',r.p))+'</span></div>'
    +spark(r.ch,r.vs>0?r.pv:null,rlbadge(r),holdOpt(r.t,CFG.dates),r.t)+cardF4(r)+vcpLine(r)+fdLine(r)+erLine(r)+szLine(r)+'<div class="c-ft">'+foot+'</div></a>';
}
var LEGEND='<div class="legend"><span><i style="background:var(--line)"></i>株価（直近6か月）</span>'
  +'<span><i style="background:var(--ma50)"></i>50日線</span>'
  +'<span><i style="background:repeating-linear-gradient(90deg,var(--ma200) 0 4px,transparent 4px 6px)"></i>200日線</span>'
  +'<span><i style="background:repeating-linear-gradient(90deg,var(--pv) 0 2px,transparent 2px 4px)"></i>ピボット（VCP）</span>'
  +'<span class="tip">チャートをタップで拡大 ・ それ以外をタップで TradingView</span></div>';
function mini(ch){
  return ch&&ch.c?'<svg class="mini" viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden="true"><polyline points="'+pts(dec(ch.c)).join(' ')+'"/></svg>':'';
}
/* 一覧の行の右側（PC だけ）。CFG.row = [[項目, 見出し, 幅], …] */
function xcell(k,r){
  var g,c=COLS[k]||{};
  if(k==='f4')return r.f4?r.f4.map(function(v){return v?'DCBA'[v-1]:'—';}).join(' '):'—';
  if(k==='tag'){g=tagOf(r);return g?'<span class="tg-'+g[0]+'">'+esc(g[2])+'</span>':'<span class="mu">—</span>';}
  if(k==='ed')return r.ek==null?'<span class="mu">—</span>':'<span'+(r.ek<=EW?' class="dn"':'')+'>'+mdy(r.ed)+'</span>';
  if(k==='ir')return irbadge(r)||'<span class="mu">—</span>';
  if(k==='rs')return esc(fmt('rs',r.rs));
  return '<span class="'+tone(c.type,r[k])+'">'+esc(fmt(c.type,r[k]))+'</span>';
}
function dl(k,v){return v?'<div><dt>'+k+'</dt><dd>'+v+'</dd></div>':'';}
function detail(r){
  var g=tagOf(r),known=r.i&&r.i!=='Unknown',ch=r.ch||{};
  return '<div class="ld">'+f4Line(r)
    +'<dl class="kv2">'+dl('会社',esc(r.n||''))
    +(g?dl('買い場','<span class="tg-'+g[0]+'">'+esc(g[1])+'</span>'):'')
    +dl('52週高値から',r.h==null?'':'<span class="num">'+esc(fmt('high',r.h))+'</span>')
    +dl('ベース',r.bc==null?'':'<span class="'+tone('basen',r.bc)+'">'+r.bc+'回目</span>')
    +('ed' in r?dl('次の決算',r.ek==null?'未定':'<span'+(r.ek<=EW?' class="dn"':'')+'>'+mdy(r.ed)+'（'+(r.ek===0?'今日':r.ek+'日後')+'）</span>'):'')
    +dl('業種',known?irbadge(r)+' '+esc(r.i):'')+dl('テーマ',thbadge(r))+dl('セクター',esc(fmt('sector',r.s)))
    +dl('注目度',r.ps==null?'':r.ps+'点')+dl('連続で通過',r.sk>1?r.sk+'日':'')+'</dl>'
    +'<div>'+spark(r.ch,r.vs>0?r.pv:null,rlbadge(r),holdOpt(r.t,CFG.dates),r.t)
    +'<p class="ch-n">白 株価・<span style="color:var(--ma50)">橙 50日線</span>'+(ch.m200?'・<span style="color:var(--ma200)">紫 200日線</span>':'')
    +(r.vs>0?'・<span style="color:var(--pv)">水色 ピボット</span>':'')+'</p></div>'
    +('fg' in r?fdLine(r):'')+szLine(r)
    +'<a class="btn" href="'+TV+encodeURIComponent(r.t)+'" target="_blank" rel="noopener">TradingView で見る</a></div>';
}
function row(r){
  var g=tagOf(r),o=!!st.open[r.t];
  return '<div class="lr"><button type="button" class="lr-b" data-o="'+esc(r.t)+'" aria-expanded="'+o+'">'
    +'<span class="lr-n"><span class="lr-t"><b>'+esc(r.t)+'</b>'
    +(HOLD[r.t]?'<span class="badge hb">保有中</span>':WATCH[r.t]?'<span class="badge wb">監視中</span>':'')+(r.new?'<span class="badge">新規</span>':'')
    +'<small>'+(r.rs!=null?'RS '+r.rs.toFixed(1):r.h!=null?'高値から '+esc(fmt('high',r.h)):'')+'</small></span>'
    +'<span class="lr-i">'+esc(r.i&&r.i!=='Unknown'?r.i:r.n||'')+'</span></span>'
    +'<span>'+mini(r.ch)+'</span>'
    +'<span class="lr-p num"><span>'+esc(fmt('price',r.p))+'</span><span class="'+tone('chg',r.d)+'">'+esc(fmt('chg',r.d))+'</span></span>'
    +(CFG.row||[]).map(function(c){return '<span class="lx num">'+xcell(c[0],r)+'</span>';}).join('')
    +(g?'<span class="lr-g tg-'+g[0]+'">'+esc(g[1])+'</span>':'')+'</button>'+(o?detail(r):'')+'</div>';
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
  if(c.type==='fund')return '<td class="'+cl+'" title="EPS の前年同期比（直近）／売上">'+(v==null?'<span class="mu">—</span>':'<b class="'+GC[v]+'">'+GS[v]+'</b> <span class="mu">'
    +esc(gtxt((r.fe||[])[0]))+' / '+esc(gtxt(r.fr))+'</span>')+'</td>';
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
    +(list.length<ROWS.length?list.length+' / ':'')+ROWS.length+'銘柄'+(CFG.cnote?'・'+CFG.cnote:'');
  // 絞り込みの数（閉じていても分かるように）
  var nf=(st.sec?1:0)+(st.ind?1:0)+(st.thm?1:0)+CFG.filters.filter(function(f){return !f.main&&st.f[f.id];}).length;
  $('flt-n').textContent=nf?'（'+nf+'）':'';$('flt').classList.toggle('on',nf>0);
  var kc=document.querySelectorAll('.kc.tap');
  for(var j=0;j<kc.length;j++)kc[j].classList.toggle('on',!!st.tk&&kc[j].getAttribute('data-kl')===st.tkl);
  $('sec').value=st.sec;$('ind').value=st.ind;$('thm').value=st.thm;
  if(st.view==='table'){out.innerHTML=table(list);}
  else if(!list.length){out.innerHTML='<div class="empty">条件に合う銘柄がありません。絞り込みを外してください。</div>';}
  else{
    var shown=list.slice(0,st.limit),rest=list.length-shown.length;
    var X=CFG.row||[];
    if(st.view==='card')out.innerHTML=LEGEND+'<div class="grid">'+shown.map(card).join('')+'</div>'
      +(rest>0?'<button class="more" id="more">さらに表示（残り '+rest+' 銘柄）</button>':'');
    else out.innerHTML='<div class="lt" style="--gt:minmax(130px,1fr) 84px 80px 70px '+X.map(function(c){return c[2];}).join(' ')+'">'
      +'<div class="lh" aria-hidden="true"><span>銘柄</span><span>直近6か月</span><span>株価</span><span>前日比</span>'
      +X.map(function(c){return '<span>'+c[1]+'</span>';}).join('')+'</div>'+shown.map(row).join('')+'</div>'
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
// 絞り込みボタンには該当する銘柄数を付ける。よく使うもの（main）はいつも見える場所、残りは「ほかの条件」の中
function chipH(f){
  var n=ROWS.filter(function(r){return fpass(f,r);}).length;
  return '<button type="button" class="chip" data-id="'+f.id+'" aria-pressed="false"><span>'+esc(f.label)+'</span><b class="cn num">'+n+'</b></button>';}
$('chips-m').innerHTML=CFG.filters.filter(function(f){return f.main;}).map(chipH).join('');
$('chips').innerHTML=CFG.filters.filter(function(f){return !f.main;}).map(chipH).join('');
$('flt').addEventListener('click',function(){var b=$('flt-b');b.hidden=!b.hidden;$('flt').setAttribute('aria-expanded',!b.hidden);});

$('q').addEventListener('input',function(e){st.q=e.target.value.trim();st.limit=PAGE;render();});
$('sec').addEventListener('change',function(e){st.sec=e.target.value;st.limit=PAGE;render();});
$('ind').addEventListener('change',function(e){st.ind=e.target.value;st.limit=PAGE;render();});
$('thm').addEventListener('change',function(e){st.thm=e.target.value;st.limit=PAGE;render();});
$('sort').addEventListener('change',function(e){var p=e.target.value.split(':');st.sort=p[0];st.dir=p[1];render();});
function chipTap(e){
  var c=e.target.closest('.chip');if(!c)return;
  var id=c.getAttribute('data-id');st.f[id]=!st.f[id];c.classList.toggle('on',st.f[id]);c.setAttribute('aria-pressed',st.f[id]);st.limit=PAGE;render();}
$('chips').addEventListener('click',chipTap);$('chips-m').addEventListener('click',chipTap);
$('view').addEventListener('click',function(e){
  var b=e.target.closest('button');if(!b)return;st.view=b.getAttribute('data-v');
  try{localStorage.setItem('view',st.view);}catch(x){}render();});
var RBY={};ROWS.forEach(function(r){RBY[r.t]=r;});
$('list-body').addEventListener('click',function(e){
  if(e.target.id==='more'){st.limit+=PAGE;render();return;}
  var lb=e.target.closest('.lr-b');     // 行をタップ: 詳しい内容を開く・閉じる
  if(lb){var k0=lb.getAttribute('data-o'),o0=!st.open[k0];st.open[k0]=o0;lb.setAttribute('aria-expanded',o0);
    if(o0)lb.insertAdjacentHTML('afterend',detail(RBY[k0]));else if(lb.nextElementSibling)lb.nextElementSibling.remove();return;}
  var z=e.target.closest('.c-ch.zm');   // カード・詳細の中のチャート: 拡大チャート（カードのそれ以外の場所は TradingView）
  if(z){e.preventDefault();var t=z.getAttribute('data-t'),r=RBY[t]||{},o=holdOpt(t,null)||{};
    o.name=r.n||'';if(r.vs>0&&r.pv>0)o.pv=r.pv;bigChart(t,o);return;}
  var th=e.target.closest('th[data-k]');if(!th)return;
  var k=th.getAttribute('data-k');
  if(st.sort===k)st.dir=st.dir==='asc'?'desc':'asc';
  else{st.sort=k;st.dir=COLS[k].num&&!COLS[k].asc?'desc':'asc';}
  render();});
/* 株数の計算の設定（保有銘柄の欄の下）*/
var szf=$('sz-form');
function szSum(){var t=SZ.cap>0?''+(SZ.cap/10000).toLocaleString('ja-JP')+'万円・損失上限'+SZ.risk+'%'
  +(fmul()<1?'（不調のため今は'+(+(SZ.risk*fmul()).toFixed(2))+'%）':'')+'・1銘柄'+SZ.max+'%まで・損切り−'+SZ.sl+'%'
  +'・ドル円 '+(fxr()||'—')+(SZ.fx>0?'':'（自動）'):'未設定（資金を入れると銘柄ごとに株数の目安が出ます）';$('sz-sum').textContent=t;}
if(szf){
  ['cap','risk','max','sl','fx'].forEach(function(k){szf.elements[k].value=SZ[k]!=null?SZ[k]:'';});
  if(CFG.fx)szf.elements.fx.placeholder='自動: '+CFG.fx;
  szSum();
  szf.addEventListener('submit',function(e){
    e.preventDefault();var num=function(k){var v=parseFloat(szf.elements[k].value);return v>0?v:null;};
    SZ={cap:num('cap'),risk:num('risk')||1,max:num('max')||25,sl:num('sl')||7.5,fx:num('fx')};
    try{localStorage.setItem('sizing',JSON.stringify(SZ));}catch(x){alert('この端末のブラウザでは保存できませんでした');}
    sizing();szSum();$('sz').open=false;render();
    try{window.dispatchEvent(new Event('sizing-changed'));}catch(x){}});
}
window.addEventListener('form-changed',function(){sizing();if(szf)szSum();render();});
/* 上の数字のパネル（本日ブレイクなど）のタップ → その銘柄だけに絞り込み。もう一度タップで解除 */
function kpiPick(el){
  var l=el.getAttribute('data-kl');
  if(st.tk&&st.tkl===l){st.tk=null;st.tkl='';}
  else{
    st.tk={};el.getAttribute('data-tk').split(',').forEach(function(t){st.tk[t]=1;});st.tkl=l;
    // ほかの絞り込みは外す（パネルの数字と一覧の件数をそろえる）
    st.q=st.sec=st.ind=st.thm='';$('q').value='';st.f={};
    var cs=document.querySelectorAll('.chip');for(var i=0;i<cs.length;i++){cs[i].classList.remove('on');cs[i].setAttribute('aria-pressed','false');}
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
    """新高値ページの見出しに出す地合いバッジ（押すと「今日」の画面へ）"""
    v = market_env.verdict(env)
    if not v:
        return ""
    icon, label, desc = REGIME_TEXT[v["level"]]
    return (f'<a class="rgb rg-{v["level"]}" href="index.html" title="{html.escape(desc)}">'
            f'地合い {icon} {label}</a>')


# 地合いの結論（今日の画面の先頭）: 見出しと説明。投入の上限は HOLD_JS の EXPO と同じ
VERDICT_TEXT = {
    market_env.GOOD:    ("新規の買いを検討できる", "S&P500 が上向きの200日線より上です。投入は25%から始め、利益が出たら増やします。"),
    market_env.CAUTION: ("新規の買いは少なめに", "上昇の勢いか、市場の広がりが弱い状態です。投入は資金の50%までにします。"),
    market_env.BAD:     ("新規の買いは見送り", "S&P500 が200日線の下です。買うとしても、投入は資金の25%までにします。"),
}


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
    # 判定の見出し（アイコン・良い/悪い）は折りたたみの要約行に出すので、ここは内訳だけ
    return (
        f'<div class="rg rg-{v["level"]}">'
        f'<ul class="rg-c">{items}</ul>'
        '<p class="rg-n">判定：S&amp;P500 が200日線の下なら「悪い」。200日線の上で200日線が上向き、'
        'かつ下の3項目のうち2つ以上なら「良好」。それ以外は「注意」。'
        '過去10年の検証では、S&amp;P500 が上向きの200日線より上のときのブレイクは平均 +0.7%、それ以外は −0.2%。</p>'
        '</div>'
    )


def steps_html(env: dict | None) -> str:
    """買い始めの 3 段階（FTD → 売り抜け → ブレイクの継続）。行を押すと根拠を開く"""
    st = market_env.steps(env)
    if not st:
        return ""
    items = "".join(
        f'<li class="s-{x["st"]}"><details><summary><span class="s3-t">{html.escape(x["title"])}</span>'
        f'<b class="s3-h">{html.escape(x["head"])}</b></summary>'
        f'<p class="s3-d">{html.escape(x["text"])}</p></details></li>' for x in st)
    return f'<h2>買い始めの3段階</h2><ol class="s3">{items}</ol>{STEP_NOTE}'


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

    # 先頭は結論だけ。指数・市場の広がり・判定の内訳は「詳しく」を開くと出る
    v = market_env.verdict(env)
    if v:
        title, desc = VERDICT_TEXT[v["level"]]
        head = (f'<p class="mk-k">地合い：{REGIME_TEXT[v["level"]][1]}</p><h2 class="vd rg-{v["level"]}">{title}</h2>'
                f'<p class="vd-d">{html.escape(desc)}</p>')
    else:
        head = '<h2 class="vd">地合い（市場環境）</h2>'
    return (
        f'<section id="market">{head}'
        f'<details class="mkd"><summary>詳しく（新高値 {nh}・新安値 {nl}）</summary>'
        f'{regime_banner(env)}'
        f'<div class="mk-grid">{"".join(cards)}</div>'
        '<p class="mk-note">新高値・新安値は52週高値（安値）の1%以内</p>'
        f'</details>{steps_html(env)}</section>'
    )


# 10 年の検証（results/backtest_ftd.md）で差が出なかったので、投入の目安や採点には使わず、参考表示にとどめる
STEP_NOTE = (
    '<details class="s3-n"><summary>参考表示です。過去10年の検証では、3つそろっても成績は良くなりませんでした（くわしく）</summary><p>'
    'ブレイク 18,654件を、その日の状態で分けた PF（利益の合計÷損失の合計。1 を超えればプラス）：<br>'
    '① FTD が有効 1.11／なし 1.12。FTD の基準を少し変えると優劣も入れ替わる。<br>'
    '② FTD 後の売り抜け日 0〜2日 1.21／3〜4日 1.09／5日以上 0.96。少ないほど良いが、前半の期間では差がはっきりしない。<br>'
    '③ 上昇を続けている割合 50%以上 1.03／50%未満 1.24。期待と逆で、前半・後半とも同じ向き。<br>'
    '3つそろう 1.07／そろわない 1.11。<br>'
    'このため、3段階は投入の目安・今日の注目の採点には使っていません。</p></details>'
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
# 株価は毎日の実行で docs/prices.json（全銘柄の直近 1 日の終値・高値・安値）に書き出し、ブラウザで読んで判定する。
HOLD_SL, HOLD_TP = 0.075, 0.20   # 空欄のときの損切り -7.5% / 利確 +20%
HOLD_BE_R = 2       # 含み益が損切り幅（買値 − 損切り）の 2 倍になったら「損切りを買値へ上げる」
HOLD_HV = 150       # 売りのサイン「大商いの下げ」: 下げた日の出来高が 50 日平均の 150% 以上
HOLD_CLIMAX = 25    # 売りのサイン「急騰」: 15 営業日で +25% 以上（クライマックスの可能性。一部利確を検討）
# 自分の調子（never get bold when running cold）: 続けて 3 回負け、または直近 5 回で 4 回負けたら「不調」→ 1 回のリスクを半分に
FORM_STREAK, FORM_IN5, FORM_MUL = 3, 4, 0.5
EARNINGS_WARN_DAYS = 14   # 決算までこの日数以内なら警告
PRICES_FILE = "prices.json"


def _px(v: float) -> float:
    return round(float(v), 2 if v >= 1 else 4)


CLIMAX_DAYS = 15   # 売りのサイン「急騰」: この営業日数での上昇率を見る


def prices_payload(close: dict, high: dict, low: dict, earn: dict | None = None,
                   volume: dict | None = None) -> dict:
    """保有銘柄・監視リストの判定用: {"date": 取引日, "e": {ティッカー: 次の決算日},
    "p": {ティッカー: [終値, 高値, 安値, 前日比%, 50日線, 20日線, 出来高の50日平均比%, 15日の上昇率%]}（直近 1 日）}"""
    volume = volume or {}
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
        m20 = float(c.iloc[-20:].mean()) if len(c) >= 20 else None
        vp = None
        v = volume.get(t)
        if v is not None and len(v) >= 51:
            avg = float(v.iloc[-51:-1].mean())
            vp = round(float(v.iloc[-1]) / avg * 100) if avg > 0 else None
        base = float(c.iloc[-1 - CLIMAX_DAYS]) if len(c) > CLIMAX_DAYS else None
        r15 = round((last / base - 1) * 100, 1) if base and base > 0 else None
        p[t] = [_px(last), _px(max(hi, last)), _px(min(lw, last)), round((last / prev - 1) * 100, 2),
                _px(m50) if m50 else None, _px(m20) if m20 else None, vp, r15]
    # code: コードの版（GitHub Actions が渡す）。同じ日・同じ版の二重実行を省くのに使う（check_published.py）
    return {"date": market_date(close), "code": os.environ.get("CODE_SHA", ""), "p": p, "e": earn or {}}


def write_prices(close: dict, high: dict, low: dict, earn: dict | None = None,
                 path: str = os.path.join("docs", PRICES_FILE), volume: dict | None = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(prices_payload(close, high, low, earn, volume), fh, ensure_ascii=False, separators=(",", ":"))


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


# ── 拡大チャート（ミニチャートをタップしたときに開く。高値・安値・終値の足と出来高）────────
BIG_DAYS = 252      # 1 年分
OHLC_DIR = "ohlc"


def _enc(s, lo: float, span: float, width: int) -> str:
    """lo〜lo+span を 0〜32^width-1 に正規化して 32 進 width 桁に詰める。欠損は "-" × width"""
    top = 32 ** width - 1
    out = []
    for v in s:
        if v is None or pd.isna(v):
            out.append("-" * width)
            continue
        n = min(top, max(0, int(round((float(v) - lo) / span * top))))
        out.append("".join(_B32[(n >> (5 * k)) & 31] for k in range(width - 1, -1, -1)))
    return "".join(out)


def big_chart_payload(close: pd.Series, high=None, low=None, volume=None, days: int = BIG_DAYS):
    """
    拡大チャート用の 1 銘柄分のデータ。
      d0 / dd: 最初の日付と、そこからの日数の差（32 進 2 桁ずつ）
      h, l, c: 高値・安値・終値（lo〜hi を 32 進 3 桁）  m50, m200: 移動平均（同 2 桁）
      v, va:   出来高と 50 日平均（0〜vx を 32 進 3 桁）
    """
    if close is None:
        return None
    c = close.dropna()
    if len(c) < 30:
        return None
    idx = c.index

    def align(s, fill):
        if s is None or not len(s):
            return fill.copy()
        return s.reindex(idx).astype(float).fillna(fill)

    h = align(high, c)
    lw = align(low, c)
    h, lw = h.where(h >= c, c), lw.where(lw <= c, c)
    v = align(volume, pd.Series(0.0, index=idx)).clip(lower=0)
    m50, m200, va = c.rolling(50).mean(), c.rolling(200).mean(), v.rolling(50).mean()

    sl = slice(-days, None)
    c, h, lw, v, m50, m200, va = (s.iloc[sl] for s in (c, h, lw, v, m50, m200, va))
    allv = pd.concat([h, lw, m50, m200]).dropna()
    lo, hi = float(allv.min()), float(allv.max())
    span = (hi - lo) or 1.0
    vx = float(max(v.max(), va.max() if va.notna().any() else 0)) or 1.0

    d = c.index
    gaps = [(d[i] - d[i - 1]).days for i in range(1, len(d))]
    out = {
        "d0": d[0].strftime("%Y-%m-%d"),
        "dd": "".join(_B32[min(g, 1023) >> 5] + _B32[min(g, 1023) & 31] for g in gaps),
        "lo": _num(lo, 4), "hi": _num(hi, 4), "vx": int(round(vx)),
        "h": _enc(h, lo, span, 3), "l": _enc(lw, lo, span, 3), "c": _enc(c, lo, span, 3),
        "m50": _enc(m50, lo, span, 2),
        "v": _enc(v, 0.0, vx, 3), "va": _enc(va, 0.0, vx, 3),
    }
    if m200.notna().any():
        out["m200"] = _enc(m200, lo, span, 2)
    return out


def write_big_charts(close: dict, high: dict, low: dict, volume: dict,
                     out_dir: str = os.path.join("docs", OHLC_DIR)) -> int:
    """全銘柄の拡大チャートを 1 銘柄 1 ファイル（ohlc/SYRE.json）に書く。ブラウザはタップした銘柄の分だけ読む"""
    os.makedirs(out_dir, exist_ok=True)
    for f in os.listdir(out_dir):          # 前回の古いファイル（上場廃止の銘柄など）を消す
        if f.endswith(".json"):
            os.remove(os.path.join(out_dir, f))
    n = 0
    for t, c in close.items():
        if not re.fullmatch(r"[A-Z][A-Z.\-]{0,9}", str(t)):
            continue
        p = big_chart_payload(c, high.get(t), low.get(t), volume.get(t))
        if p:
            with open(os.path.join(out_dir, f"{t}.json"), "w", encoding="utf-8") as fh:
                json.dump(p, fh, ensure_ascii=False, separators=(",", ":"))
            n += 1
    return n


HOLD_CSS = """
#hold-alert:empty{display:none}
#hold-alert{margin:1rem var(--gx) 0;padding:.8rem 1rem;border-radius:10px;font-size:.95rem;font-weight:700;line-height:1.6;
  background:var(--dn-bg);border:1px solid var(--dn)}
#hold-alert div+div{margin-top:.2rem}
.al-o{color:#fb923c}.al-y{color:var(--y)}
#hold>h2{font-size:1.6rem;line-height:1.35;padding-top:1.2rem;padding-bottom:.8rem}
.hgrid{display:flex;flex-direction:column;gap:.8rem;padding:0 var(--gx)}
.hc{background:var(--s);border:1px solid var(--b2);border-radius:14px;padding:1.1rem;font-size:.93rem;display:flex;flex-direction:column;gap:.8rem}
.hc.st-stop{border-color:var(--dn)}.hc.st-take{border-color:var(--up)}.hc.st-ma,.hc.st-hv{border-color:#fb923c}
.hc.st-be,.hc.st-near,.hc.st-cl,.hc.st-m20,.hc.st-lv{border-color:var(--y)}
.hc.st-go{border-color:var(--pv)}.hc.st-in{border-color:var(--up)}
.hc-top{display:flex;justify-content:space-between;align-items:flex-start;gap:.8rem}
.hc-id,.hc-pl{display:flex;flex-direction:column;min-width:0}
.hc-id small,.hc-pl small{font-size:.9rem;color:var(--m)}
.hc-pl{align-items:flex-end;text-align:right}
.hc-pl b{font-size:1.75rem;line-height:1.2}
/* 状態・売りのサイン */
.hc-sg{display:flex;flex-wrap:wrap;gap:.35rem}
.hs{font-size:.87rem;font-weight:700;border-radius:8px;padding:.15rem .6rem;background:var(--s2);color:var(--ln2)}
.hs.st-stop{color:var(--ink);background:var(--dn)}.hs.st-take{color:var(--ink);background:var(--up)}
.hs.st-ma{color:var(--ink);background:#fb923c}.hs.st-hv{color:#fb923c}
.hs.st-be,.hs.st-near,.hs.st-lv{color:var(--ink);background:var(--y)}.hs.st-cl,.hs.st-m20{color:var(--y)}
.hs.st-go{color:var(--ink);background:var(--pv)}.hs.st-in{color:var(--up)}
/* 損切り〜利確のどこにいるか: 細い縦線が買値、丸が今の株価 */
.hb-b{position:relative;height:8px;border-radius:4px;background:#2b4168;margin:.25rem 0 .55rem}
.hb-b i{position:absolute;top:-3px;width:2px;height:14px;margin-left:-1px;background:var(--m)}
.hb-b em{position:absolute;top:-4px;width:16px;height:16px;margin-left:-8px;border-radius:8px;background:var(--t)}
.hb-l{display:flex;justify-content:space-between;gap:.8rem;font-size:.9rem;line-height:1.5}
.hb-l span:last-child{text-align:right}
.hc-act{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.hc-act button,.hf-btn button,.hc-del{font:inherit;font-weight:500;color:var(--t);background:none;min-height:44px;
  border:1px solid var(--b);border-radius:10px;padding:0 1rem;cursor:pointer}
.hc-del{color:var(--dn);align-self:flex-start;margin-top:.6rem}
.hc .c-ch{margin:0}
.hc-mo>summary{cursor:pointer;color:var(--m);font-size:.9rem;padding:.65rem 0}
.hc-mo{margin-bottom:-.6rem}.hc-mo[open]{margin-bottom:0}
.hc-mo .kv2{margin-top:.5rem;font-size:.9rem}
.hold-empty{padding:0 var(--gx);font-size:.95rem;color:var(--ln2);line-height:1.75}
.hold-tools{display:flex;flex-direction:column;gap:.4rem;padding:.9rem var(--gx) 0;font-size:.87rem;color:var(--m)}
.hold-tools button{font:inherit;font-size:1rem;font-weight:700;min-height:48px;border-radius:10px;cursor:pointer;
  border:1px solid var(--b);background:none;color:var(--t)}
.hold-tools #hold-add{background:var(--p);border-color:var(--p);color:var(--ink)}
/* 投入の目安: 4 段のうち、今どこまで入れてよいか */
.stp{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:4px;padding:.4rem var(--gx) .6rem;font-weight:600;text-align:center}
.stp span{padding:.5rem 0;border-radius:8px;background:var(--s);color:var(--m)}
.stp .on{background:var(--p);color:var(--ink)}
.stp-w{padding:0 var(--gx);font-size:.95rem;line-height:1.75;color:var(--ln2)}
.pf .kv2{padding:.5rem var(--gx) 0;font-size:.93rem}
/* メニュー（監視リスト・履歴・株数の計算・書き出し） */
.hm-l{margin-top:1.4rem;padding:0 var(--gx) 1rem}
.hm-l .fold>summary{font-size:1.07rem}
.hm-b{padding:.9rem 0 1.2rem}
.hm-b .hold-tools,.hm-b .hgrid,.hm-b form{padding-left:0;padding-right:0;margin-left:0;margin-right:0}
.hm-b>p{font-size:.87rem;color:var(--m);line-height:1.7;margin-bottom:.6rem}
#hold form{margin:.9rem var(--gx) 0;display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,200px),1fr));gap:.8rem}
#hold>form{padding:1rem;background:var(--s);border:1px solid var(--p);border-radius:14px}
#hold .hm-b form{margin:0 0 1rem}
#hold form[hidden]{display:none}
#hold form label{display:flex;flex-direction:column;gap:.25rem;font-size:.87rem;color:var(--m)}
#hold form input{background:var(--bg);color:var(--t);border:1px solid var(--b);border-radius:10px;
  min-height:44px;padding:0 .8rem;font:inherit;font-size:16px;min-width:0}
.hf-btn{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:.5rem}
.hf-btn button[type=submit],#xf-out{color:var(--ink);background:var(--p);border-color:var(--p);font-weight:700}
.sf-t{grid-column:1/-1;margin:0;font-weight:700}
.hs-an p{margin:.35rem 0;font-size:.9rem;line-height:1.7}
.hs-sum{display:flex;flex-wrap:wrap;gap:.2rem 1.1rem;font-size:.93rem;margin:0 0 .4rem}
.hs-sum b{font-size:1.05rem}
.hs-tb{width:100%;border-collapse:collapse;font-size:.9rem}
.hs-tb th,.hs-tb td{padding:.45rem .5rem .45rem 0;border-bottom:1px solid var(--b2);text-align:left;white-space:nowrap}
.hs-tb th{color:var(--m);font-weight:500;font-size:.87rem}
.hs-tb td.r,.hs-tb th.r{text-align:right}
.hs-tb button{font:inherit;font-size:.87rem;color:var(--t);background:none;border:1px solid var(--b);border-radius:8px;min-height:40px;padding:0 .6rem;cursor:pointer}
.hs-tb button+button{margin-left:.25rem}
.hs-tb tr.ed td:not(:last-child){background:rgba(240,210,100,.08)}
.hs-wrap{overflow-x:auto}
/* 狭い画面で表を横に動かさなくても「編集」「削除」を押せるように、ボタンの列を右端に固定 */
.hs-tb td:last-child{position:sticky;right:0;background:var(--bg);padding-left:.5rem;padding-right:0}
.xf p{font-size:.9rem;line-height:1.75;margin:0 0 .7rem}
.xf textarea{width:100%;background:var(--s);color:var(--t);border:1px solid var(--b);border-radius:10px;
  padding:.6rem .8rem;font-size:16px;font-family:ui-monospace,monospace}
.xf .hf-btn{margin-top:.5rem}
"""

HOLD_HTML = """
<section id="hold">
  <h2>保有銘柄</h2>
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
  <form id="sell-form" hidden autocomplete="off">
    <p class="sf-t" id="sell-t"></p>
    <label>売値（$）<input name="sp" type="number" step="any" min="0" required inputmode="decimal"></label>
    <label>売った日（米国の現地日付）<input name="sd" type="date" required title="日本時間の 0 時〜朝 6 時に約定した場合は、前の日の日付"></label>
    <label>売った株数（空欄なら全部）<input name="sh" type="number" step="any" min="0" inputmode="decimal"></label>
    <div class="hf-btn"><button type="submit">売却を記録</button><button type="button" id="sell-cancel">キャンセル</button></div>
  </form>
  <div class="hold-tools"><button type="button" id="hold-add">買った銘柄を追加</button><span id="hold-date"></span>
    <span>この端末のブラウザだけに保存します。他の人や他の端末からは見えません。</span></div>
  <div id="hold-pf"></div>
  <div class="hm-l">
  <details class="fold" id="watch">
    <summary>監視リスト<span id="watch-sum" class="mu"></span></summary>
    <div class="hm-b">
      <p>買いたい銘柄と買う価格（ピボット）を登録すると、終値で上抜けたときに画面の上で知らせます。</p>
      <div id="watch-list"></div>
      <form id="watch-form" hidden autocomplete="off">
        <label>ティッカー<input name="t" required placeholder="例: PANW" autocapitalize="characters" spellcheck="false"></label>
        <label>ピボット（$）<input name="pv" type="number" step="any" min="0" required inputmode="decimal"></label>
        <label>損切り（$）空欄ならピボット −7.5%<input name="sl" type="number" step="any" min="0" inputmode="decimal"></label>
        <label>メモ（任意）<input name="m" maxlength="60"></label>
        <div class="hf-btn"><button type="submit">保存</button><button type="button" id="watch-cancel">キャンセル</button></div>
      </form>
      <div class="hold-tools"><button type="button" id="watch-add">監視する銘柄を追加</button></div>
    </div>
  </details>
  <details class="fold" id="hist">
    <summary>売買の履歴<span id="hist-sum" class="mu"></span></summary>
    <div class="hm-b">
    <form id="trade-form" hidden autocomplete="off">
      <p class="sf-t" id="trade-t"></p>
      <label>ティッカー<input name="t" required autocapitalize="characters" spellcheck="false"></label>
      <label>買値（$）<input name="bp" type="number" step="any" min="0" required inputmode="decimal"></label>
      <label>売値（$）<input name="sp" type="number" step="any" min="0" required inputmode="decimal"></label>
      <label>株数（任意）<input name="sh" type="number" step="any" min="0" inputmode="decimal"></label>
      <label>買った日（米国の現地日付・任意）<input name="bd" type="date"></label>
      <label>売った日（米国の現地日付）<input name="sd" type="date" required></label>
      <div class="hf-btn"><button type="submit">保存</button><button type="button" id="trade-cancel">キャンセル</button></div>
    </form>
    <div id="hist-body"></div>
    </div>
  </details>
  <details class="fold" id="sz">
    <summary>株数の計算<span id="sz-sum" class="mu"></span></summary>
    <div class="hm-b">
    <form id="sz-form" autocomplete="off">
      <label>資金（円）<input name="cap" type="number" step="any" min="0" inputmode="decimal" placeholder="例: 1000000"></label>
      <label>1回の損失の上限（資金の%）<input name="risk" type="number" step="any" min="0" inputmode="decimal" placeholder="1"></label>
      <label>1銘柄の上限（資金の%）<input name="max" type="number" step="any" min="0" inputmode="decimal" placeholder="25"></label>
      <label>損切り（買値から −%）<input name="sl" type="number" step="any" min="0" inputmode="decimal" placeholder="7.5"></label>
      <label>ドル円（空欄なら自動）<input name="fx" type="number" step="any" min="0" inputmode="decimal"></label>
      <div class="hf-btn"><button type="submit">保存</button></div>
    </form>
    </div>
  </details>
  <details class="fold" id="xfer">
    <summary>書き出し・読み込み</summary>
    <div class="hm-b xf">
      <p>保有銘柄・監視リスト・売買の履歴・株数の計算の設定を、別の端末へ移したり控えたりするための文字列です。
        「書き出してコピー」→ LINE の自分宛てメモなどで別の端末へ送る → その端末で下の欄に貼り付けて「読み込み」。</p>
      <textarea id="xf-text" rows="4" spellcheck="false" aria-label="書き出した文字列" placeholder="ここに貼り付けて「読み込み」"></textarea>
      <div class="hf-btn"><button type="button" id="xf-out">書き出してコピー</button><button type="button" id="xf-in">読み込み</button></div>
    </div>
  </details>
  </div>
</section>
"""

HOLD_JS = r"""
(function(){
var KEY='holdings',SL=__SL__,TP=__TP__,BE_R=__BER__,HV=__HV__,CLX=__CLX__,NEAR=0.03,EW=__EW__;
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
var TK='trades';
function loadT(){try{var a=JSON.parse(localStorage.getItem(TK)||'[]');return Array.isArray(a)?a:[];}catch(e){return [];}}
function storeT(a){try{localStorage.setItem(TK,JSON.stringify(a));return true;}
  catch(e){alert('この端末のブラウザでは保存できませんでした（プライベートモードなど）');return false;}}
var H=load(),T=loadT(),P=null,edit=-1,CH={},CHA={};
function usd(v){return v==null?'—':'$'+(v>=1?v.toFixed(2):v.toFixed(4));}
function pct(v){return (v>0?'+':'')+v.toFixed(1)+'%';}
function cls(v){return v>0?'up':v<0?'dn':'mu';}
function lines(h){return {sl:h.sl>0?h.sl:h.bp*(1-SL),tp:h.tp>0?h.tp:h.bp*(1+TP),sa:!(h.sl>0),ta:!(h.tp>0)};}
// 売りのサイン。判定は直近 1 日の高値・安値・終値と出来高（場中のリアルタイムではない）
// q = [終値, 高値, 安値, 前日比%, 50日線, 20日線, 出来高の50日平均比%, 15日の上昇率%]
function rmul(h,c,L){var r=h.bp-L.sl;return r>0?(c-h.bp)/r:null;}  // 含み益が損切り幅の何倍か（R）
function signals(h,q,L){
  if(!q)return [P?['na','株価データなし']:['na','読み込み中']];
  var c=q[0],hi=q[1],lo=q[2],s=[],R=rmul(h,c,L),m50=q[4]&&c<q[4];
  if(lo<=L.sl)s.push(['stop','損切りライン到達']);
  if(hi>=L.tp)s.push(['take','利確ライン到達']);
  if(m50)s.push(['ma','50日線割れ']);
  if(q[6]!=null&&q[6]>=HV&&q[3]<0)s.push(['hv','大商いの下げ（出来高 '+q[6]+'%）']);
  if(q[7]!=null&&q[7]>=CLX&&c>h.bp)s.push(['cl','急騰（15日で +'+Math.round(q[7])+'%）：一部利確を検討']);
  if(q[5]&&c<q[5]&&!m50)s.push(['m20','20日線割れ']);
  if(R!=null&&R>=BE_R&&L.sl<h.bp)s.push(['be','+'+R.toFixed(1)+'R：損切りを買値へ']);
  if(c<=L.sl*(1+NEAR)&&lo>L.sl)s.push(['near','損切りに接近']);
  if(!s.length)s.push(['ok','保有中']);
  return s;
}
/* 資金・リスクの設定（株数の計算の欄で保存）とドル円 */
function szGet(){try{return JSON.parse(localStorage.getItem('sizing')||'null')||{};}catch(e){return {};}}
function capUsd(z){var fx=z.fx>0?z.fx:(window.SITE&&window.SITE.fx)||null;return z.cap>0&&fx?{usd:z.cap/fx,fx:fx}:null;}
function dl(k,v){return v?'<div><dt>'+k+'</dt><dd class="num">'+v+'</dd></div>':'';}
/* 損切り〜利確の棒。細い縦線が買値、丸が今の株価（外に出たら端に置く） */
function posBar(h,L,c){
  var at=function(v){return Math.max(0,Math.min(100,(v-L.sl)/(L.tp-L.sl)*100)).toFixed(1)+'%';};
  var d=function(v,out){return out||'あと '+pct((v/c-1)*100);};
  return '<div>'+(L.tp>L.sl?'<div class="hb-b" role="img" aria-label="損切り '+usd(L.sl)+' から利確 '+usd(L.tp)+' のあいだの、買値と今の株価の位置">'
      +'<i style="left:'+at(h.bp)+'"></i>'+(c!=null?'<em style="left:'+at(c)+'"></em>':'')+'</div>':'')
    +'<div class="hb-l num"><span><span class="dn">損切り '+usd(L.sl)+'</span>'+(c!=null?'<br>'+d(L.sl,c<=L.sl?'終値がライン以下':''):'')+'</span>'
    +'<span><span class="up">利確 '+usd(L.tp)+'</span>'+(c!=null?'<br>'+d(L.tp,c>=L.tp?'終値がライン以上':''):'')+'</span></div></div>';
}
var OPN={};   // 「くわしく」を開いたままにする（株価の読み込みで描き直しても閉じない）
function card(h,i){
  var q=P&&P.p?P.p[h.t]:null,L=lines(h),S=signals(h,q,L),s=S[0],cu=capUsd(szGet()),c=q?q[0]:null;
  var pl=q?(c/h.bp-1)*100:null,R=q?rmul(h,c,L):null;
  var ed=P&&P.e?P.e[h.t]:null,ek=ed?daysTo(ed):null,er=ek!=null&&ek>=0,ew=er&&ek<=EW;
  var rk=cu&&h.sh>0?(h.bp-L.sl)*h.sh/cu.usd*100:null;  // この銘柄で損切りしたときの損失（資金の %）
  var x='<div class="hc st-'+s[0]+'"><div class="hc-top"><span class="hc-id"><a class="c-tk" href="'+TV+encodeURIComponent(h.t)
    +'" target="_blank" rel="noopener">'+esc(h.t)+'</a><small>'+(h.sh>0?h.sh+'株・':'')+'買値 '+usd(h.bp)+'</small></span>'
    +(q?'<span class="hc-pl num"><b class="'+cls(pl)+'">'+pct(pl)+'</b><small>今 '+usd(c)+'（<span class="'+cls(q[3])+'">'+pct(q[3])+'</span>）</small></span>':'')+'</div>';
  var sg=S.filter(function(z){return z[0]!=='ok';}).map(function(z){return '<span class="hs st-'+z[0]+'">'+esc(z[1])+'</span>';}).join('')
    +(ew?'<span class="hs st-near">決算まで'+(ek===0?'：今日':ek+'日')+'</span>':'');
  if(sg)x+='<div class="hc-sg">'+sg+'</div>';
  var cf=CH[h.t[0]];
  if(cf&&cf.c&&cf.c[h.t]&&window.MiniChart)x+=window.MiniChart.spark(cf.c[h.t],{bd:h.bd,bp:h.bp,sl:L.sl,dates:cf.dates},h.t);
  x+=posBar(h,L,c)+'<div class="hc-act"><button type="button" data-s="'+i+'">売った</button><button type="button" data-e="'+i+'">編集</button></div>';
  x+='<details class="hc-mo" data-t="'+esc(h.t)+'"'+(OPN[h.t]?' open':'')+'><summary>くわしく</summary>';
  x+='<dl class="kv2">'+dl('買った日',h.bd?esc(h.bd.replace(/-/g,'/')):'')
    +(q&&h.sh>0?dl('損益の額','<span class="'+cls(pl)+'">'+(c>=h.bp?'+':'−')+'$'+Math.abs((c-h.bp)*h.sh).toFixed(0)+'</span>'):'')
    +(R!=null?dl('含み益は損切り幅の',(R>=0?'+':'')+R.toFixed(1)+'倍'):'')
    +(q&&q[4]?dl('50日線',usd(q[4])+' <span class="'+(c<q[4]?'dn':'mu')+'">'+(c<q[4]?'終値が下':'あと '+pct((q[4]/c-1)*100))+'</span>'):'')
    +(q?dl('前日の値幅',usd(q[2])+' 〜 '+usd(q[1])):'')
    +(er?dl('次の決算','<span class="'+(ew?'dn':'')+'">'+(+ed.slice(5,7))+'/'+(+ed.slice(8,10))+'（'+(ek===0?'今日':ek+'日後')+'）</span>'):'')
    +(rk!=null?dl('損切りになったら',rk>0?'資金の −'+rk.toFixed(1)+'%':'それでも利益'):'')
    +(L.sa||L.ta?dl('自動で決めたライン',[L.sa?'損切り −'+(SL*100)+'%':'',L.ta?'利確 +'+Math.round(TP*100)+'%':''].filter(Boolean).join('・')):'')
    +'</dl><button type="button" class="hc-del" data-d="'+i+'">保有銘柄から削除</button></details></div>';
  return [x,S,ew?ek:null];
}
function render(){
  var alerts={stop:[],take:[],ma:[],hv:[],cl:[],m20:[],be:[],er:[]},out=H.map(function(h,i){var r=card(h,i);
    r[1].forEach(function(z){if(alerts[z[0]])alerts[z[0]].push(h.t);});
    if(r[2]!=null)alerts.er.push(h.t+'（'+(r[2]===0?'今日':r[2]+'日後')+'）');return r[0];});
  $('hold-list').innerHTML=H.length?'<div class="hgrid">'+out.join('')+'</div>'
    :'<p class="hold-empty">買った銘柄を登録すると、損切り・利確ラインに届いたときに画面の上で知らせます（毎日 19 時ごろの更新で判定）。</p>';
  var a=[];
  if(alerts.stop.length)a.push('<div class="dn">損切りライン到達：'+esc(alerts.stop.join('、'))+'</div>');
  if(alerts.take.length)a.push('<div class="up">利確ライン到達：'+esc(alerts.take.join('、'))+'</div>');
  if(alerts.ma.length)a.push('<div class="al-o">50日線割れ（売りの目安）：'+esc(alerts.ma.join('、'))+'</div>');
  if(alerts.hv.length)a.push('<div class="al-o">大商いの下げ（天井のサインに注意）：'+esc(alerts.hv.join('、'))+'</div>');
  if(alerts.m20.length)a.push('<div class="al-y">20日線割れ（勢いが落ちた）：'+esc(alerts.m20.join('、'))+'</div>');
  if(alerts.cl.length)a.push('<div class="al-y">急騰（一部利確を検討）：'+esc(alerts.cl.join('、'))+'</div>');
  if(alerts.be.length)a.push('<div style="color:var(--y)">↑ 含み益が損切り幅の'+BE_R+'倍（損切りを買値へ）：'+esc(alerts.be.join('、'))+'</div>');
  if(alerts.er.length)a.push('<div style="color:var(--y)">決算が近い：'+esc(alerts.er.join('、'))+'</div>');
  var F=form();formPub(F);
  if(F.lv==='cold')a.unshift('<div class="dn">自分の調子が不調（'+esc(formWhy(F))+'）：新規は控えて現金を厚めに。再開は1回のリスクを半分に（株数の目安は半分で計算）</div>');
  var wa=watch_();
  if(wa.length)a.unshift('<div class="up">ピボット超え（監視リスト）'+(F.lv==='cold'?'※不調中・株数は半分':'')+'：'+esc(wa.join('、'))+'</div>');
  $('hold-alert').innerHTML=a.join('');
  pf();
  $('hold-date').textContent=H.length&&P&&P.date?'株価は '+P.date+' の終値（高値・安値でライン到達を判定）':'';
  history_();
}
/* ── 自分の調子（ミネルヴィニ「never get bold when running cold」）──
   直近の売買から判定。不調なら 1 回のリスクを半分にし、新規を控えるよう知らせる。
   不調: 続けて 3 回以上負け、または直近 5 回で 4 回以上負け。好調: 直近 10 回（5 回以上）で勝率 50% 以上・損益の合計がプラス・直近は勝ち */
var FORM={streak:__FST__,in5:__FIN5__,mul:__FMUL__},FLV=null;
function form(){
  var r=T.filter(function(x){return x.sp>0&&x.bp>0;}).map(function(x,i){return {pl:(x.sp/x.bp-1)*100,d:x.sd||'',i:i};});
  r.sort(function(a,b){return b.d.localeCompare(a.d)||b.i-a.i;});  // 新しい順
  var f={lv:'na',n:r.length,mul:1,k:0};
  if(r.length<3)return f;
  while(f.k<r.length&&r[f.k].pl<=0)f.k++;  // 直近から続けて負けた回数
  var r10=r.slice(0,10),l5=r.slice(0,5).filter(function(x){return x.pl<=0;}).length;
  f.n10=r10.length;f.w10=r10.filter(function(x){return x.pl>0;}).length;f.l5=l5;
  f.s10=r10.reduce(function(s,x){return s+x.pl;},0);
  if(f.k>=FORM.streak||(r.length>=5&&l5>=FORM.in5)){f.lv='cold';f.mul=FORM.mul;}
  else if(f.n10>=5&&f.w10*2>=f.n10&&f.s10>0&&f.k===0)f.lv='hot';
  else f.lv='mid';
  return f;
}
function formTxt(f){
  return f.lv==='cold'?'不調':f.lv==='hot'?'好調':f.lv==='mid'?'普通':'判定なし';
}
function formWhy(f){
  if(f.lv==='na')return '売買が3回たまると判定します';
  return '直近'+f.n10+'回で'+f.w10+'勝'+(f.n10-f.w10)+'敗'+(f.k?'・'+f.k+'回続けて負け':'');
}
function formPub(f){  // 一覧のカードの株数の目安（別のスクリプト）にも反映する
  window.SITE_FORM={lv:f.lv,mul:f.mul};
  if(FLV!==f.lv){FLV=f.lv;try{window.dispatchEvent(new Event('form-changed'));}catch(x){}}
}
/* ── 資金全体のリスクと、地合いに合わせた投入の目安（ミネルヴィニの段階的な投入）── */
var EXPO={good:[100,'◎良好','〜100%（勝てているときだけ段階的に増やす）'],caution:[50,'△注意','〜50%（新規は少なめに）'],
  bad:[25,'✕悪い','0〜25%（新規は見送り）']};
/* 段階的な投入: 試し買い 25% から始め、保有株の合計が利益のときだけ 50 → 75 → 100% と 1 段ずつ上げる。上限は地合い */
var STEPS=[25,50,75,100];
function stepUp(cap,now,pl,lv){
  if(lv==='cold')return {to:Math.min(cap,25),why:'自分の調子が不調。試し買いまで'};
  if(now==null||pl==null)return {to:Math.min(cap,25),why:'試し買いから。保有株に利益が出たら増やす'};
  var i=0;while(i<3&&now>STEPS[i]+0.5)i++;
  var here=STEPS[i],pt='保有株の合計 '+(pl>0?'+':'')+pl.toFixed(1)+'%';
  if(pl<=0)return {to:Math.min(cap,here),why:pt+'。利益が出るまで増やさない'};
  var full=now>=here*0.8,to=full&&i<3?STEPS[i+1]:here;  // 今の段をほぼ使い切ってから次の段へ
  if(to>cap)return {to:cap,why:pt+'。地合いの上限まで'};
  return {to:to,why:pt+(full&&i<3?'。次の段へ増やしてよい':'。この段の中で増やしてよい')};
}
function pf(){
  var el=$('hold-pf');if(!el)return;
  var ex=EXPO[window.SITE&&window.SITE.regime];
  if(H.length&&!P){el.innerHTML='';return;}
  var cu=capUsd(szGet()),inv=0,rb=0,rc=0,n=0,miss=0,gain=0,cost=0;
  H.forEach(function(h){var q=P.p?P.p[h.t]:null;if(!(h.sh>0)||!q){miss++;return;}
    var L=lines(h),c=q[0];n++;inv+=c*h.sh;gain+=(c-h.bp)*h.sh;cost+=h.bp*h.sh;rb+=(L.sl-h.bp)*h.sh;rc+=(Math.min(L.sl,c)-c)*h.sh;});
  var x='',F=form(),ip=cu&&n?inv/cu.usd*100:null;
  if(ex){
    var s=stepUp(ex[0],ip,cost>0?gain/cost*100:null,F.lv);
    x+='<h2>投入の目安は'+s.to+'%まで</h2><div class="stp num" aria-hidden="true">'
      +STEPS.map(function(v){return '<span'+(v<=s.to?' class="on"':'')+'>'+v+'%</span>';}).join('')+'</div>'
      +'<p class="stp-w">'+esc(s.why)+'。地合い「'+ex[1].slice(1)+'」の上限は'+ex[0]+'%です。'
      +(ip!=null&&ip>ex[0]+0.5?'<b class="dn">今の投入は上限を超えています。</b>':'')+'</p>';
  }
  var d='';
  if(ip!=null){
    var b=rb/cu.usd*100,cc=rc/cu.usd*100;
    d+=dl('今の投入','<b'+(ex&&ip>ex[0]+0.5?' class="dn"':'')+'>'+ip.toFixed(0)+'%</b>（$'+Math.round(inv).toLocaleString('en-US')+'）')
      +dl('全部が損切りになったら','<b class="'+(b<0?'dn':'up')+'">'+(b<0?'−':'+')+Math.abs(b).toFixed(1)+'%</b>（買値から）')
      +dl('今の株価から損切りまで','<b class="dn">−'+Math.abs(cc).toFixed(1)+'%</b>');
  }
  if(F.lv!=='na')d+=dl('自分の調子','<span title="'+esc(formWhy(F))+'"><b class="'+(F.lv==='cold'?'dn':F.lv==='hot'?'up':'')+'">'+formTxt(F)+'</b>'
    +(F.lv==='cold'?'（新規は控える・リスク半分）':F.lv==='hot'&&ex&&ex[0]>=100?'（段階的に増やしてよい）':'')+'</span>');
  if(d)x+='<dl class="kv2">'+d+'</dl>';
  if(n&&!cu)x+='<p class="stp-w mu">下の「株数の計算」で資金を入れると、今の投入と全体のリスク（資金の何%）が出ます。</p>';
  if(miss)x+='<p class="stp-w mu">株数が未入力か株価がない '+miss+' 件は含めていません。</p>';
  el.innerHTML=x?'<div class="pf">'+x+'</div>':'';
}
/* ── 監視リスト: {t, pv: ピボット（買う価格）, sl: 損切り（任意）, m: メモ} ── */
var WK='watch';
function loadW(){try{var a=JSON.parse(localStorage.getItem(WK)||'[]');return Array.isArray(a)?a:[];}catch(e){return [];}}
function storeW(a){try{localStorage.setItem(WK,JSON.stringify(a));
  try{window.dispatchEvent(new Event('watch-changed'));}catch(x){}return true;}
  catch(e){alert('この端末のブラウザでは保存できませんでした（プライベートモードなど）');return false;}}
var W=loadW(),wedit=-1,fromW=-1;
function wstate(w,q){
  if(!q)return P?['na','株価データなし']:['na','読み込み中'];
  var c=q[0],pc=c/(1+q[3]/100),v=q[6],up=function(){return 'あと '+((w.pv/c-1)*100).toFixed(1)+'%';};
  if(c>w.pv*1.05)return ['ext','+5%超：追いかけない'];
  if(c>=w.pv){
    if(pc<w.pv)return [v!=null&&v<100?'lv':'go',v!=null&&v<100?'本日超え・出来高不足':'本日ピボット超え'];
    return ['in','ピボット超え（買える範囲）'];
  }
  if(q[1]>=w.pv)return ['near','場中に抜けて押し戻された'];
  return [c>=w.pv*0.97?'near':'ok',up()];
}
function wcard(w,i){
  var q=P&&P.p?P.p[w.t]:null,s=wstate(w,q),z=szGet(),cu=capUsd(z);
  var e=q&&q[0]>w.pv?q[0]:w.pv,sl=w.sl>0?w.sl:e*(1-(z.sl>0?z.sl:SL*100)/100),n=null;
  if(cu&&e>sl)n=Math.max(0,Math.floor(Math.min(cu.usd*(z.risk>0?z.risk:1)*form().mul/100/(e-sl),cu.usd*(z.max>0?z.max:25)/100/e)));
  var ed=P&&P.e?P.e[w.t]:null,ek=ed?daysTo(ed):null;
  return '<div class="hc wc st-'+s[0]+'"><div class="hc-top"><span class="hc-id"><a class="c-tk" href="'+TV+encodeURIComponent(w.t)
    +'" target="_blank" rel="noopener">'+esc(w.t)+'</a>'+(w.m?'<small>'+esc(w.m)+'</small>':'')+'</span>'
    +(q?'<span class="hc-pl num"><span>今 '+usd(q[0])+'</span><small class="'+cls(q[3])+'">'+pct(q[3])+'</small></span>':'')+'</div>'
    +'<div class="hc-sg"><span class="hs st-'+s[0]+'">'+esc(s[1])+'</span>'+(q&&q[4]&&q[0]<q[4]?'<span class="hs st-m20">50日線の下</span>':'')
    +(ek!=null&&ek>=0&&ek<=EW?'<span class="hs st-near">決算まで'+(ek===0?'：今日':ek+'日')+'（またいで買わない）</span>':'')+'</div>'
    +'<dl class="kv2">'+dl('ピボット',usd(w.pv)+'（'+usd(w.pv*1.05)+' まで）')
    +dl('損切り',usd(sl)+' <span class="dn">−'+((1-sl/e)*100).toFixed(1)+'%</span>')+(n!=null?dl('株数の目安',n+'株'):'')
    +(q&&q[6]!=null?dl('出来高（50日平均比）','<span class="'+(q[6]>=100?'up':'mu')+'">'+q[6]+'%</span>'):'')
    +(ek!=null&&ek>EW?dl('次の決算',(+ed.slice(5,7))+'/'+(+ed.slice(8,10))+'（'+ek+'日後）'):'')+'</dl>'
    +'<div class="hc-act"><button type="button" data-wb="'+i+'">買った</button><button type="button" data-we="'+i+'">編集</button></div>'
    +'<button type="button" class="hc-del" style="margin:0" data-wd="'+i+'">監視リストから削除</button></div>';
}
function watch_(){  // 監視リストを描き、ピボット超えの銘柄を返す
  var el=$('watch-list');if(!el)return [];
  $('watch-sum').textContent=W.length?W.length+'銘柄':'';
  el.innerHTML=W.length?'<div class="hgrid">'+W.map(wcard).join('')+'</div>':'';
  var out=[];
  W.forEach(function(w){var q=P&&P.p?P.p[w.t]:null,s=wstate(w,q);
    if(s[0]==='go'||s[0]==='lv')out.push(w.t+(q&&q[6]!=null?'（出来高 '+q[6]+'%）':''));});
  return out;
}
function openW(i){
  var f=$('watch-form'),w=i>=0?W[i]:{};wedit=i;f.hidden=false;
  ['t','pv','sl','m'].forEach(function(k){f.elements[k].value=w[k]!=null?w[k]:'';});f.elements.t.focus();
}
$('watch-add').addEventListener('click',function(){openW(-1);});
$('watch-cancel').addEventListener('click',function(){$('watch-form').hidden=true;});
$('watch-form').elements.t.addEventListener('change',function(e){  // 一覧にある銘柄なら VCP のピボットを入れる
  var f=$('watch-form'),t=e.target.value.trim().toUpperCase(),pv=window.SITE&&window.SITE.pv?window.SITE.pv(t):null;
  if(pv&&!f.elements.pv.value)f.elements.pv.value=pv;
});
$('watch-form').addEventListener('submit',function(e){
  e.preventDefault();var f=e.target,num=function(k){var v=parseFloat(f.elements[k].value);return v>0?v:null;};
  var t=f.elements.t.value.trim().toUpperCase().replace(/^\$/,'');
  if(!/^[A-Z][A-Z.\-]{0,6}$/.test(t)){alert('ティッカーを確認してください');return;}
  var w={t:t,pv:num('pv'),sl:num('sl'),m:f.elements.m.value.trim().slice(0,60)||null};
  if(!w.pv){alert('ピボット（買う価格）を入れてください');return;}
  if(w.sl&&w.sl>=w.pv){alert('損切りはピボットより下にしてください');return;}
  var n=W.slice();if(wedit>=0)n[wedit]=w;else n.push(w);
  if(!storeW(n))return;W=n;f.hidden=true;render();
});
$('watch-list').addEventListener('click',function(e){
  var b=e.target.closest('button');if(!b)return;
  if(b.hasAttribute('data-we'))openW(+b.getAttribute('data-we'));
  if(b.hasAttribute('data-wd')){var i=+b.getAttribute('data-wd');
    if(confirm(W[i].t+' を監視リストから削除しますか？')){var n=W.slice();n.splice(i,1);if(storeW(n)){W=n;render();}}}
  if(b.hasAttribute('data-wb')){var j=+b.getAttribute('data-wb'),w=W[j],q=P&&P.p?P.p[w.t]:null;
    openForm(-1,{t:w.t,bp:q&&q[0]>=w.pv?q[0]:w.pv,sl:w.sl,bd:nyToday()});fromW=j;
    $('hold-form').scrollIntoView({behavior:'smooth',block:'center'});}
});
/* ── 売買の履歴（売った銘柄）: {t, bp: 買値, sh: 株数, bd: 買った日, sp: 売値, sd: 売った日} ── */
function md(s){return s?(+s.slice(5,7))+'/'+(+s.slice(8,10)):'—';}
function days(a,b){return a&&b?Math.round((Date.parse(b)-Date.parse(a))/864e5):null;}
function history_(){
  var b=$('hist-body');if(!b)return;
  if(!T.length){$('hist-sum').textContent='まだありません';
    b.innerHTML='<p>保有銘柄のカードの「売った」を押すと、ここに損益が記録されます。</p>';return;}
  var rows=T.map(function(r,i){return {r:r,i:i,pl:(r.sp/r.bp-1)*100,amt:r.sh>0?(r.sp-r.bp)*r.sh:null};});
  rows.sort(function(a,b){return (b.r.sd||'').localeCompare(a.r.sd||'')||b.i-a.i;});
  var w=rows.filter(function(x){return x.pl>0;}),l=rows.filter(function(x){return x.pl<=0;});
  var avg=function(a){return a.length?a.reduce(function(s,x){return s+x.pl;},0)/a.length:null;};
  var tot=rows.reduce(function(s,x){return s+(x.amt||0);},0),hasAmt=rows.some(function(x){return x.amt!=null;});
  var aw=avg(w),al=avg(l);
  $('hist-sum').textContent=rows.length+'回・勝率 '+Math.round(w.length/rows.length*100)+'%'+(hasAmt?'・合計 '+(tot>=0?'+':'−')+'$'+Math.abs(tot).toFixed(0):'');
  b.innerHTML='<div class="hs-sum num"><span>勝ち <b class="up">'+w.length+'</b>（平均 '+(aw!=null?pct(aw):'—')+'）</span>'
    +'<span>負け <b class="dn">'+l.length+'</b>（平均 '+(al!=null?pct(al):'—')+'）</span>'
    +(aw!=null&&al!=null&&al<0?'<span>損益比 <b>'+(aw/-al).toFixed(2)+'</b></span>':'')
    +(hasAmt?'<span>合計 <b class="'+cls(tot)+'">'+(tot>=0?'+':'−')+'$'+Math.abs(tot).toFixed(0)+'</b></span>':'')+'</div>'
    +analysis(rows,w,l,aw,al)
    +'<div class="hs-wrap"><table class="hs-tb"><thead><tr><th>銘柄</th><th>買った日→売った日</th><th class="r">買値→売値</th>'
    +'<th class="r">損益</th><th class="r">金額</th><th></th></tr></thead><tbody>'
    +rows.map(function(x){var r=x.r,d=days(r.bd,r.sd);
      return '<tr'+(x.i===tedit?' class="ed"':'')+'><td><b>'+esc(r.t)+'</b></td><td class="num">'+md(r.bd)+' → '+md(r.sd)+(d!=null?' <span class="mu">('+d+'日)</span>':'')+'</td>'
        +'<td class="r num">'+usd(r.bp)+' → '+usd(r.sp)+'</td><td class="r num '+cls(x.pl)+'">'+pct(x.pl)+'</td>'
        +'<td class="r num '+(x.amt!=null?cls(x.amt):'mu')+'">'+(x.amt!=null?(x.amt>=0?'+':'−')+'$'+Math.abs(x.amt).toFixed(0)+' <span class="mu">'+r.sh+'株</span>':'—')+'</td>'
        +'<td class="r"><button type="button" data-he="'+x.i+'">編集</button><button type="button" data-hd="'+x.i+'">削除</button></td></tr>';}).join('')
    +'</tbody></table></div>';
}
/* 成績の分析: 期待値・保有日数・損益分岐の勝率・成績から見た損切り幅（平均利益の 1/3〜1/2、上限 10%） */
function analysis(rows,w,l,aw,al){
  var ex=rows.reduce(function(s,x){return s+x.pl;},0)/rows.length;
  var hd=function(a){var d=a.map(function(x){return days(x.r.bd,x.r.sd);}).filter(function(v){return v!=null;});
    return d.length?Math.round(d.reduce(function(s,v){return s+v;},0)/d.length):null;};
  var dw=hd(w),dl=hd(l),mx=l.length?Math.min.apply(null,l.map(function(x){return x.pl;})):null;
  var cur=szGet().sl>0?szGet().sl:SL*100,p=[],F=form();
  if(F.lv!=='na')p.push('自分の調子：<b class="'+(F.lv==='cold'?'dn':F.lv==='hot'?'up':'')+'">'+formTxt(F)+'</b>（'+esc(formWhy(F))+'）'
    +(F.lv==='cold'?'。<span class="dn">新規は控え、再開は1回のリスクを半分に。勝ちが戻ってから元の大きさへ。</span>'
      :F.lv==='hot'?'。勝てているときだけ、段階的に大きくしてよい。':''));
  var x='<div class="hs-sum num"><span>期待値 <b class="'+cls(ex)+'">'+pct(ex)+'</b>／回</span>'
    +(dw!=null||dl!=null?'<span>平均の保有 勝ち <b>'+(dw!=null?dw+'日':'—')+'</b>・負け <b>'+(dl!=null?dl+'日':'—')+'</b></span>':'')
    +(mx!=null?'<span>最大の負け <b class="dn">'+pct(mx)+'</b></span>':'')+'</div>';
  if(aw!=null&&al!=null&&al<0){
    var be=100/(1+aw/-al),wr=w.length/rows.length*100;
    p.push('この損益比（'+(aw/-al).toFixed(2)+'）なら、勝率 <b>'+Math.round(be)+'%</b> 以上で黒字（今 '+Math.round(wr)+'%）。');
    if(-al>aw/2)p.push('<span class="dn">平均の損失が平均の利益の半分を超えています。損切りを早めに。</span>');
  }
  if(aw!=null&&aw>0){
    var lo=aw/3,hi=Math.min(aw/2,10);
    p.push('損切りの目安：平均の利益 '+pct(aw)+' の 1/3〜1/2 → <b>'+(lo>=hi?hi.toFixed(1):lo.toFixed(1)+'〜'+hi.toFixed(1))+'%</b>（上限 10%。今の設定 −'+cur+'%）'
      +(cur>hi+0.05?'。<span class="dn">今の設定は広すぎます</span>':''));
  }
  if(dw!=null&&dl!=null&&dl>dw)p.push('<span class="dn">負けを勝ちより長く持っています。損は早く切り、利は伸ばす。</span>');
  if(rows.length<10)p.push('<span class="mu">まだ '+rows.length+' 回なので参考程度です（10回以上で見直すのがおすすめ）。</span>');
  return x+(p.length?'<div class="hs-an">'+p.map(function(t){return '<p>'+t+'</p>';}).join('')+'</div>':'');
}
var tedit=-1;
function openTrade(i){  // 履歴の 1 件を直す（実際の約定値と違ったときなど）
  var f=$('trade-form'),r=T[i];if(!r)return;tedit=i;f.hidden=false;
  $('trade-t').textContent=r.t+'（'+md(r.sd)+' 売り）の記録を直す';
  ['t','bp','sp','sh','bd','sd'].forEach(function(k){f.elements[k].value=r[k]!=null?r[k]:'';});
  history_();f.scrollIntoView({behavior:'smooth',block:'nearest'});f.elements.bp.focus();
}
function closeTrade(){tedit=-1;$('trade-form').hidden=true;history_();}
$('trade-cancel').addEventListener('click',closeTrade);
$('trade-form').addEventListener('submit',function(e){
  e.preventDefault();var f=e.target,r=T[tedit];if(!r)return;
  var num=function(k){var v=parseFloat(f.elements[k].value);return v>0?v:null;};
  var t=f.elements.t.value.trim().toUpperCase().replace(/^\$/,'');
  if(!/^[A-Z][A-Z.\-]{0,6}$/.test(t)){alert('ティッカーを確認してください');return;}
  var bp=num('bp'),sp=num('sp'),sd=f.elements.sd.value,bd=f.elements.bd.value||null;
  if(!bp||!sp||!sd){alert('買値・売値・売った日を入れてください');return;}
  if(bd&&sd<bd&&!confirm('売った日が買った日より前です。このまま保存しますか？'))return;
  var n=T.slice();n[tedit]=Object.assign({},r,{t:t,bp:bp,sp:sp,sh:num('sh'),bd:bd,sd:sd});
  if(!storeT(n))return;T=n;tedit=-1;f.hidden=true;render();  // 成績・自分の調子も計算し直す
});
$('hist-body').addEventListener('click',function(e){
  var eb=e.target.closest('button[data-he]');if(eb){openTrade(+eb.getAttribute('data-he'));return;}
  var b=e.target.closest('button[data-hd]');if(!b)return;var i=+b.getAttribute('data-hd'),r=T[i];
  if(!confirm(r.t+'（'+md(r.sd)+' 売り）の記録を削除しますか？'))return;
  if(tedit>=0){tedit=-1;$('trade-form').hidden=true;}  // 番号がずれるので編集中のフォームは閉じる
  var n=T.slice();n.splice(i,1);if(storeT(n)){T=n;render();}  // 自分の調子も判定し直す
});
var sellI=-1;
function nyToday(){try{return new Date().toLocaleDateString('en-CA',{timeZone:'America/New_York'});}catch(e){return '';}}
function openSell(i){
  var h=H[i],f=$('sell-form'),q=P&&P.p?P.p[h.t]:null;sellI=i;$('hold-form').hidden=true;f.hidden=false;
  $('sell-t').textContent=h.t+' を売った（買値 '+usd(h.bp)+(h.sh>0?'・'+h.sh+'株':'')+'）';
  f.elements.sp.value=q?q[0]:'';f.elements.sd.value=nyToday();f.elements.sh.value='';
  f.elements.sh.placeholder=h.sh>0?'全部: '+h.sh:'';f.elements.sp.focus();
}
$('sell-cancel').addEventListener('click',function(){$('sell-form').hidden=true;});
$('sell-form').addEventListener('submit',function(e){
  e.preventDefault();var f=e.target,h=H[sellI];if(!h)return;
  var sp=parseFloat(f.elements.sp.value),sd=f.elements.sd.value,sh=parseFloat(f.elements.sh.value);
  if(!(sp>0)||!sd){alert('売値と売った日を入れてください');return;}
  if(h.bd&&sd<h.bd&&!confirm('売った日が買った日より前です。このまま記録しますか？'))return;
  var part=h.sh>0&&sh>0&&sh<h.sh;
  if(h.sh>0&&sh>h.sh){alert('保有株数（'+h.sh+'株）より多くは売れません');return;}
  var tr={t:h.t,bp:h.bp,sh:sh>0?sh:(h.sh||null),bd:h.bd||null,sp:sp,sd:sd},n=H.slice();
  if(part)n[sellI]=Object.assign({},h,{sh:+(h.sh-sh).toFixed(6)});else n.splice(sellI,1);
  var nt=T.concat([tr]);if(!storeT(nt))return;T=nt;
  if(!store(n))return;H=n;f.hidden=true;render();
  $('hist').open=true;
});
/* ── 書き出し・読み込み（保有銘柄・履歴・株数の設定。別の端末へ移す） ── */
$('xf-out').addEventListener('click',function(){
  var sz=null;try{sz=JSON.parse(localStorage.getItem('sizing')||'null');}catch(x){}
  var s=JSON.stringify({app:'minervini',v:1,at:new Date().toISOString().slice(0,10),holdings:H,trades:T,watch:W,sizing:sz});
  var ta=$('xf-text');ta.value=s;ta.select();
  var ok=function(){alert('コピーしました（保有 '+H.length+' 件・履歴 '+T.length+' 件・監視 '+W.length+' 件）。別の端末の同じ欄に貼り付けて「読み込み」を押してください');};
  if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(s).then(ok,function(){
    try{document.execCommand('copy');ok();}catch(x){alert('下の欄の文字列をコピーしてください');}});
  else{try{document.execCommand('copy');ok();}catch(x){alert('下の欄の文字列をコピーしてください');}}
});
function okH(h){return h&&typeof h.t==='string'&&/^[A-Z][A-Z.\-]{0,6}$/.test(h.t)&&h.bp>0;}
$('xf-in').addEventListener('click',function(){
  var d;try{d=JSON.parse($('xf-text').value.trim());}catch(x){alert('読み込めませんでした。書き出した文字列を全部貼り付けてください');return;}
  if(!d||d.app!=='minervini'||!Array.isArray(d.holdings)){alert('この画面で書き出した文字列ではありません');return;}
  var hs=d.holdings.filter(okH),ts=(Array.isArray(d.trades)?d.trades:[]).filter(function(r){return okH(r)&&r.sp>0;});
  var ws=(Array.isArray(d.watch)?d.watch:[]).filter(function(w){return w&&typeof w.t==='string'&&/^[A-Z][A-Z.\-]{0,6}$/.test(w.t)&&w.pv>0;});
  if(!confirm('保有 '+hs.length+' 件・履歴 '+ts.length+' 件・監視 '+ws.length+' 件を読み込みます（'+(d.at||'')+' に書き出したもの）。\nこの端末の今の内容（保有 '
    +H.length+' 件・履歴 '+T.length+' 件・監視 '+W.length+' 件）は置き換わります。よろしいですか？'))return;
  try{
    localStorage.setItem(KEY,JSON.stringify(hs));localStorage.setItem(TK,JSON.stringify(ts));localStorage.setItem(WK,JSON.stringify(ws));
    if(d.sizing&&typeof d.sizing==='object')localStorage.setItem('sizing',JSON.stringify(d.sizing));
  }catch(x){alert('この端末のブラウザでは保存できませんでした（プライベートモードなど）');return;}
  location.reload();
});
function openForm(i,pre){
  var f=$('hold-form'),h=i>=0?H[i]:(pre||{});edit=i;fromW=-1;f.hidden=false;$('sell-form').hidden=true;
  ['t','bp','sh','sl','tp','bd'].forEach(function(k){f.elements[k].value=h[k]!=null?h[k]:'';});
  f.elements.t.focus();
}
$('hold-add').addEventListener('click',function(){openForm(-1);});
window.addEventListener('sizing-changed',function(){render();});
$('hold-cancel').addEventListener('click',function(){$('hold-form').hidden=true;});
$('hold-form').addEventListener('submit',function(e){
  e.preventDefault();var f=e.target,num=function(k){var v=parseFloat(f.elements[k].value);return v>0?v:null;};
  var t=f.elements.t.value.trim().toUpperCase().replace(/^\$/,'');
  if(!/^[A-Z][A-Z.\-]{0,6}$/.test(t)){alert('ティッカーを確認してください');return;}
  var h={t:t,bp:num('bp'),sh:num('sh'),sl:num('sl'),tp:num('tp'),bd:f.elements.bd.value||null};
  if(!h.bp){alert('買値を入れてください');return;}
  if(h.sl&&h.sl>=h.bp&&!confirm('損切りが買値以上です。このまま保存しますか？'))return;
  var n=H.slice();if(edit>=0)n[edit]=h;else n.push(h);
  if(!store(n))return;H=n;f.hidden=true;
  if(fromW>=0&&W[fromW]&&W[fromW].t===h.t&&confirm(h.t+' を監視リストから外しますか？')){var nw=W.slice();nw.splice(fromW,1);if(storeW(nw))W=nw;}
  fromW=-1;render();
});
$('hold-list').addEventListener('toggle',function(e){var t=e.target.getAttribute&&e.target.getAttribute('data-t');if(t)OPN[t]=e.target.open;},true);
$('hold-list').addEventListener('click',function(e){
  var z=e.target.closest('.c-ch.zm');
  if(z&&window.MiniChart){var t=z.getAttribute('data-t'),h=H.filter(function(x){return x.t===t;})[0];
    if(h){var L=lines(h);window.MiniChart.big(t,{bp:h.bp,sl:L.sl,tp:L.tp,bd:h.bd});}return;}
  var b=e.target.closest('button');if(!b)return;
  if(b.hasAttribute('data-s'))openSell(+b.getAttribute('data-s'));
  if(b.hasAttribute('data-e'))openForm(+b.getAttribute('data-e'));
  if(b.hasAttribute('data-d')){var i=+b.getAttribute('data-d');
    if(confirm(H[i].t+' を保有銘柄から削除しますか？')){var n=H.slice();n.splice(i,1);if(store(n)){H=n;render();}}}
});
var asked=false;
function prices(){  // 全銘柄の株価（数百 KB）は保有銘柄か監視リストがあるときだけ読む
  if(asked||(!H.length&&!W.length))return;asked=true;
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
""".replace("__SL__", str(HOLD_SL)).replace("__EW__", str(EARNINGS_WARN_DAYS)).replace("__TP__", str(HOLD_TP)).replace("__BER__", str(HOLD_BE_R)) \
   .replace("__HV__", str(HOLD_HV)).replace("__CLX__", str(HOLD_CLIMAX)) \
   .replace("__FST__", str(FORM_STREAK)).replace("__FIN5__", str(FORM_IN5)).replace("__FMUL__", str(FORM_MUL)) \
   .replace("__PRICES__", PRICES_FILE).replace("__CHARTS__", CHARTS_DIR)

JS = JS.replace("__HSL__", str(HOLD_SL)).replace("__HTP__", str(HOLD_TP)).replace("__OHLC__", OHLC_DIR)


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


# 画面の切り替え（今日・一覧・保有）と、ランキングのタブ切り替え（選んだタブは端末に保存）
UI_JS = """
(function(){
  var B=document.body,links=[].slice.call(document.querySelectorAll('nav a[data-tab]'));
  if(B.classList.contains('app')){
    var pos={},cur=function(){return B.getAttribute('data-tab');};
    var mark=function(){links.forEach(function(a){   // PC の上のタブは「今日と一覧」が 1 つ
      var t=cur();if(a.parentNode.className==='topnav'&&t==='list')t='today';
      if(a.getAttribute('data-tab')===t)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});};
    var go=function(t){
      if(t===cur()){window.scrollTo({top:0,behavior:'smooth'});return;}
      pos[cur()]=window.scrollY;B.setAttribute('data-tab',t);mark();window.scrollTo(0,pos[t]||0);
      try{history.replaceState(history.state,'',t==='today'?location.pathname+location.search:'#'+t);}catch(x){}
    };
    mark();
    links.forEach(function(a){a.addEventListener('click',function(e){
      if(e.ctrlKey||e.metaKey||e.shiftKey)return;e.preventDefault();go(a.getAttribute('data-tab'));});});
    window.addEventListener('hashchange',function(){var h=location.hash.slice(1);if((h==='list'||h==='hold')&&h!==cur())go(h);});
  }
  [].forEach.call(document.querySelectorAll('.tabs'),function(t){
    var bs=t.querySelectorAll('.tabbar button'),ps=t.querySelectorAll('.tabp'),key='tab:'+t.id;
    function show(i){for(var j=0;j<bs.length;j++){bs[j].classList.toggle('on',j===i);ps[j].hidden=j!==i;}}
    var i0=0;try{i0=+(localStorage.getItem(key)||0);}catch(x){}
    show(i0<bs.length?i0:0);
    [].forEach.call(bs,function(b,i){b.addEventListener('click',function(){
      show(i);try{localStorage.setItem(key,i);}catch(x){}});});
  });
})();
"""


def tabs_html(tab_id: str, panes: list) -> str:
    """タブで切り替える欄。panes = [(タブ名, 中身の HTML)]。中身が空のタブは出さない"""
    panes = [(label, body) for label, body in panes if body]
    if not panes:
        return ""
    bar = "".join(f'<button type="button">{html.escape(label)}</button>' for label, _ in panes)
    body = "".join(f'<div class="tabp">{b}</div>' for _, b in panes)
    return (f'<section class="tabs" id="{tab_id}"><div class="tabbar"><span class="seg">{bar}</span></div>'
            f'{body}</section>')


_ICONS = {
    "today": '<path d="M3 16l5-6 4 4 8-9"></path><path d="M15 5h5v5"></path><path d="M3 20h18"></path>',
    "list":  '<path d="M4 6h16M4 12h16M4 18h10"></path>',
    "hold":  '<path d="M4 8h16v11H4z"></path><path d="M9 8V5h6v3"></path>',
}


def _nav_html(app: bool) -> tuple[str, str]:
    """(PC の上のタブ, スマホの下のタブ)。app = 今日・一覧・保有のページ。それ以外のページからは index.html へ移動する"""
    def href(t):
        return "index.html" if t == "today" else f"#{t}" if app else f"index.html#{t}"

    top = "".join(f'<a href="{href(t)}" data-tab="{t}">{label}</a>' for t, label in (("today", "今日と一覧"), ("hold", "保有")))
    here = "" if app else ' aria-current="page"'
    top += f'<a href="new_highs_sector.html"{here}>新高値の業種</a>'
    bot = "".join(
        f'<a href="{href(t)}" data-tab="{t}"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{_ICONS[t]}</svg>{label}</a>'
        for t, label in (("today", "今日"), ("list", "一覧"), ("hold", "保有")))
    return (f'<nav class="topnav" aria-label="画面の切り替え">{top}</nav>',
            f'<nav class="botnav" aria-label="画面の切り替え">{bot}</nav>')


def render_page(*, title: str, run_dt: str, mkt_date: str, kpis: list,
                rows: list, cfg: dict, list_title: str, list_note: str = "",
                before_list: str = "", footer: str = "", market: str = "", badge: str = "",
                holdings: bool = False) -> str:
    """holdings=True のページは「今日・一覧・保有」の 3 画面に分ける（スマホは下のタブ、PC は今日と一覧を左右に並べる）"""
    topnav, botnav = _nav_html(holdings)
    sub = f"{int(mkt_date[5:7])}/{int(mkt_date[8:10])} の終値" if mkt_date else ""
    sub = " ・ ".join(x for x in (sub, f"更新 {run_dt}") if x)
    data = json.dumps({"cfg": cfg, "rows": rows}, ensure_ascii=False, separators=(",", ":"))
    data = data.replace("</", "<\\/")
    body_cls = ' class="app" data-tab="today"' if holdings else ""
    # 開いたときの画面を描画の前に決める（別の画面が一瞬見えないように）
    tab_js = ("<script>(function(){var h=location.hash.slice(1);if(h==='list'||h==='hold')"
              "document.body.setAttribute('data-tab',h);})();</script>") if holdings else ""
    h1 = f'<h1{" class=vh" if holdings else ""}>{html.escape(title)}</h1>'
    list_html = f"""<section id="list"{' class="v v-list"' if holdings else ""}>
  <div class="ls-h"><h2>{html.escape(list_title)}</h2><span class="count num" id="list-count"></span></div>
  <div class="ls-t"><label class="ls-q">ティッカー・会社名で検索<input type="search" id="q" autocapitalize="characters" spellcheck="false"></label>
  <div class="ls-f" id="chips-m"></div></div>
  <div class="ls-s">
    <label>並べ替え<select id="sort"></select></label>
    <button type="button" class="flt-sm" id="flt" aria-expanded="false" aria-controls="flt-b">ほかの条件<span id="flt-n"></span></button>
    <span class="seg" id="view"><button type="button" data-v="card">カード</button><button type="button" data-v="row">1行</button><button type="button" data-v="table">表</button></span>
    <div class="flt-b" id="flt-b" hidden>
      <select id="sec" aria-label="セクター"></select>
      <select id="ind" aria-label="業種"></select>
      <select id="thm" aria-label="テーマ"></select>
      <span id="chips" style="display:contents"></span>
    </div>
  </div>
  <div id="list-body"></div>
  <p class="ls-n">{html.escape(list_note)}</p>
</section>"""
    if holdings:
        main = (f'<div id="hold-alert" role="alert"></div><div class="v v-today">{market}{before_list}</div>'
                f'{list_html}<div class="v v-hold">{HOLD_HTML}</div>')
    else:
        main = f'{market}{_kpi_html(kpis) if kpis else ""}{before_list}{list_html}'

    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="dark">
<meta name="theme-color" content="#0e1726">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect width='16' height='16' rx='3' fill='%230e1726'/%3E%3Cpolyline points='2,12 6,8 9,10 14,3' fill='none' stroke='%23f2a93b' stroke-width='2'/%3E%3C/svg%3E">
<!-- スマホのホーム画面に追加したときのアイコンと、アプリ風（アドレスバーなし）表示 -->
<link rel="manifest" href="manifest.webmanifest">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="ミネルヴィニ">
<meta name="apple-mobile-web-app-status-bar-style" content="black">
<title>{html.escape(title)}</title>
<!-- 書体: 日本語は IBM Plex Sans JP、ティッカーと数字は幅の狭い IBM Plex Sans Condensed（読み込めなければ端末の書体） -->
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Condensed:wght@500;600;700&family=IBM+Plex+Sans+JP:wght@400;500;700&display=swap">
<style>{CSS}{HOLD_CSS if holdings else ""}</style>
</head>
<body{body_cls}>
{tab_js}
<header>
  <div class="hd">{h1}{topnav}{"" if holdings else badge}<p>{html.escape(sub)}</p><button type="button" id="reload" hidden>更新</button></div>
</header>
<main>
{main}
</main>
{botnav}
<footer>{html.escape(footer)}</footer>
<script type="application/json" id="stock-data">{data}</script>
<script>{JS}</script>
<script>{APP_JS}</script>
<script>{UI_JS}</script>
{"<script>" + HOLD_JS + "</script>" if holdings else ""}
</body>
</html>"""
