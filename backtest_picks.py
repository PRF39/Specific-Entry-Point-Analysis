#!/usr/bin/env python3
"""
今日の注目（自動採点・picks.py）の検証（過去データでの答え合わせ）

過去の 5 営業日ごとに、その日の終値でトレンドテンプレートを通過していた銘柄を picks.score と同じ方法で採点し、
画面に出す買い方（ピボットを上抜けたら買う）で買った場合の成績を集計する。
  - 点数の高い銘柄ほど成績が良いか（点数帯別）
  - 各項目（買い場・RS・RS 線・業種・業績・決算前）が成績に効いているか
  - 毎回の上位 5 銘柄だけを買った場合と、候補を全部買った場合・ランダムに 5 銘柄選んだ場合の比較

買い方  採点した日の終値がピボット（3 か月高値など）〜 +5% ならその終値で買う。ピボットの下なら、
        その後 WAIT_DAYS 営業日のうちに高値がピボットを超えた日にピボットで買う（窓を開けて上抜けたらその日の安値。
        始値が無いため少し有利に出る）。ピボット +5% を超えてしか買えなければ買わない
売り方  買値から -7.5% で損切り、+20% で利確、どちらも無ければ 60 営業日後の終値（同じ日に両方なら損切り）

業績の制約
  - 売上の過去データは Yahoo で直近 1 年分ほどしか取れないため、検証では EPS だけで判定する
    （◎ は出ない。EPS の条件を満たせば ○、前年割れ・赤字拡大は ✕ で対象外）
  - EPS と決算日は Yahoo の決算履歴（get_earnings_dates）。その日より前に発表された決算だけを使う
注意: 上場廃止銘柄を含まない・業種は今の分類・手数料なし。比較の目安として使う

    python backtest_picks.py --cache prices.pkl          # 株価は backtest_vcp.py と同じ形式のキャッシュを使える
    python backtest_picks.py --cache prices.pkl --no-eps # 業績を取得せずに試す
"""

import argparse
import json
import logging
import os
import random
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

import backtest_vcp as bv
import fundamentals
import new_highs_sector as nhs
import picks
import sector_data
import vcp

log = logging.getLogger(__name__)

STEP        = 5       # 採点する間隔（営業日）
WAIT_DAYS   = 10      # ピボットの下のとき、上抜けを待つ日数
HOLD_DAYS   = 60
STOP_PCT    = picks.STOP_PCT
TARGET_PCT  = 20.0
REPICK_DAYS = 20      # 上位 5 銘柄に選んだ銘柄は 20 営業日は選び直さない（同じ買いを何度も数えない）
RANDOM_RUNS = 20

REPORT_MD  = "results/backtest_picks.md"
EPS_CACHE  = "results/eps_history_cache.json"


# ────────────────────────────────────────────────────────────
# 各日の指標
# ────────────────────────────────────────────────────────────

def vcp_at(c, h, l, v, e: int) -> dict | None:
    """vcp.analyze を e 日目の終値時点で（e より後のデータは使わない）"""
    if e < vcp.AVG_VOL_DAYS + 2:
        return None
    today = float(c[e])
    for k in range(min(vcp.RECENT_DAYS, e + 1 - vcp.AVG_VOL_DAYS - 3), -1, -1):
        d = e - k
        prev = vcp._base_at(c, h, l, v, d - 1)
        if not (prev.valid and prev.pivot and c[d] > prev.pivot):
            continue
        vr = float(v[d]) / prev.avg_vol if prev.avg_vol else None
        vol_ok = vr is not None and vr >= vcp.BREAKOUT_VOL
        pct = (today / prev.pivot - 1) * 100
        if k == 0:
            st = vcp.BREAKOUT if vol_ok else vcp.LOWVOL_BREAKOUT
        elif pct < 0:
            st = vcp.FAILED
        elif pct > vcp.NEAR_PIVOT_PCT:
            st = vcp.EXTENDED
        else:
            st = vcp.RECENT if vol_ok else vcp.LOWVOL_BREAKOUT
        return {"status": st, "pivot": prev.pivot, "pct": pct}
    now = vcp._base_at(c, h, l, v, e)
    if not now.pivot or not now.valid:
        return None
    dist = (now.pivot / today - 1) * 100
    return {"status": vcp.NEAR if dist <= vcp.NEAR_PIVOT_PCT else vcp.FORMING,
            "pivot": now.pivot, "pct": (today / now.pivot - 1) * 100}


def industry_ranks(close: pd.DataFrame, days: pd.DatetimeIndex, sector_cache: str | None = None) -> pd.DataFrame:
    """各日の新高値の業種ランキング（new_highs_sector と同じ: 52 週高値 1% 以内の数 → 5% 以内の数の順）。
    業種の分からない銘柄は数えないので、sector_cache は全銘柄の業種を取得したものを使う（--fetch-sectors）"""
    cache = sector_data.load_cache(sector_cache or sector_data.CACHE_FILE)
    ind = pd.Series({t: (cache.get(t) or {}).get("industry") for t in close.columns})
    ind = ind[ind.map(lambda x: nhs._ranked(x, "Industry"))]
    c = close[ind.index]
    pct = (c / c.rolling(252, min_periods=252).max() - 1).reindex(days) * 100
    at = (pct >= nhs.AT_HIGH_PCT).T.groupby(ind).sum().T
    near = (pct >= nhs.NEAR_HIGH_PCT).T.groupby(ind).sum().T
    rk = (at * 10000 + near).where(near > 0).rank(axis=1, ascending=False, method="first")
    out = pd.DataFrame(index=days, columns=close.columns, dtype="float32")
    for name, cols in ind.groupby(ind).groups.items():
        out.loc[:, list(cols)] = np.repeat(rk[name].to_numpy("float32")[:, None], len(cols), axis=1)
    log.info(f"業種ランキング: 業種の分かる銘柄 {len(ind)}/{close.shape[1]}")
    return out


# ────────────────────────────────────────────────────────────
# 売買の再現
# ────────────────────────────────────────────────────────────

def _exit(c, h, l, j: int, px: float) -> dict:
    stop, target = px * (1 - STOP_PCT / 100), px * (1 + TARGET_PCT / 100)
    for k in range(j + 1, j + HOLD_DAYS + 1):
        if l[k] <= stop:
            return {"result": -STOP_PCT, "exit": "stop", "days": k - j}
        if h[k] >= target:
            return {"result": TARGET_PCT, "exit": "target", "days": k - j}
    return {"result": round((c[j + HOLD_DAYS] / px - 1) * 100, 2), "exit": "time", "days": HOLD_DAYS}


def trade(c, h, l, i: int, pivot: float) -> dict:
    """i 日目に採点 → ピボットを上抜けたら買う。買えなければ entered=False"""
    lim = pivot * (1 + picks.CHASE_MAX / 100)
    if c[i] >= pivot:
        return dict(entered=True, wait=0, **_exit(c, h, l, i, float(c[i]))) if c[i] <= lim \
            else {"entered": False}
    for j in range(i + 1, i + WAIT_DAYS + 1):
        if h[j] > pivot:
            px = max(pivot, float(l[j]))
            return dict(entered=True, wait=j - i, **_exit(c, h, l, j, px)) if px <= lim \
                else {"entered": False}
    return {"entered": False}


# ────────────────────────────────────────────────────────────
# 候補の採点（業績以外）
# ────────────────────────────────────────────────────────────

def candidates(data: dict, sector_cache: str | None = None) -> pd.DataFrame:
    close = pd.DataFrame(data["close"]).astype("float32")
    volume = pd.DataFrame(data["volume"]).reindex(close.index).astype("float32")
    ok, rank = bv.trend_template_mask(close, volume)
    del volume
    n = len(close.index)
    days = close.index[bv.MIN_HISTORY : n - HOLD_DAYS - WAIT_DAYS - 1 : STEP]
    log.info(f"採点日: {len(days)} 日（{days[0]:%Y-%m-%d} 〜 {days[-1]:%Y-%m-%d}）")
    irank = industry_ranks(close, days, sector_cache)
    regime = bv.market_regime(data.get("spx"))
    spx = data.get("spx")
    ok_s, rank_s = ok.reindex(days), rank.reindex(days)
    del close, ok, rank

    rows = []
    for j, t in enumerate(data["close"]):
        if j % 500 == 0:
            log.info(f"  採点: {j}/{len(data['close'])} 銘柄（候補 {len(rows)} 件）")
        m = ok_s[t].fillna(False).to_numpy(bool)
        if not m.any():
            continue
        cs = data["close"][t]
        hs = data["high"][t].reindex(cs.index).fillna(cs)
        ls = data["low"][t].reindex(cs.index).fillna(cs)
        vs = data["volume"][t].reindex(cs.index).fillna(0)
        c, h, l, v = (s.to_numpy("float64") for s in (cs, hs, ls, vs))
        hi3 = hs.shift(picks.HIGH_SKIP).rolling(picks.HIGH_DAYS - picks.HIGH_SKIP).max().to_numpy()
        rng = ((hs.rolling(picks.RANGE_DAYS).max() - ls.rolling(picks.RANGE_DAYS).min()) / cs * 100).to_numpy()
        avgv = vs.shift(1).rolling(50).mean().to_numpy()
        if spx is not None:
            rs = cs / spx.reindex(cs.index).ffill()
            rs_nh = (rs >= rs.rolling(252).max() * (1 - 1e-9)).to_numpy()
        else:
            rs_nh = np.zeros(len(cs), bool)
        px_nh = (cs >= cs.rolling(252).max() * (1 - 1e-9)).to_numpy()
        bull = (regime.reindex(cs.index).ffill().fillna(False).to_numpy(bool)
                if regime is not None else np.zeros(len(cs), bool))
        pos = cs.index.get_indexer(days)
        for di in np.nonzero(m)[0]:
            i = int(pos[di])
            if i < bv.MIN_HISTORY or i + WAIT_DAYS + HOLD_DAYS >= len(c) or not hi3[i] > 0:
                continue
            vc = vcp_at(c, h, l, v, i)
            r = {
                "Ticker": t, "Price": float(c[i]),
                "VCP_Status": vcp.STATUS_KEY.get(vc["status"]) if vc else None,
                "Pivot": vc["pivot"] if vc else None, "Pivot_Pct": vc["pct"] if vc else None,
                "High_3M": float(hi3[i]), "High_3M_Pct": (c[i] / hi3[i] - 1) * 100,
                "Range_10D_Pct": float(rng[i]),
                "Volume_Pct": float(v[i] / avgv[i] * 100) if avgv[i] > 0 else None,
                "RS_Rank": float(rank_s[t].iloc[di]),
                "RS_Line_New_High": bool(rs_nh[i]), "RS_Line_Lead": bool(rs_nh[i] and not px_nh[i]),
                "Industry_Rank": float(irank[t].iloc[di]) if irank[t].iloc[di] == irank[t].iloc[di] else None,
            }
            s = picks.score(r, days[di].date())
            if not s:
                continue
            pts, why, _ = picks._setup(r)
            tr = trade(c, h, l, i, s["pivot"])
            rows.append({
                "date": days[di].strftime("%Y-%m-%d"), "ticker": t, "score": s["score"],
                "p_setup": pts, "setup": why, "rs": r["RS_Rank"],
                "rsl": "lead" if r["RS_Line_Lead"] else "nh" if r["RS_Line_New_High"] else "",
                "ir": r["Industry_Rank"], "h3": round(r["High_3M_Pct"], 2), "rng": round(r["Range_10D_Pct"], 1),
                "vol": r["Volume_Pct"], "vcp": r["VCP_Status"] or "", "bull": bool(bull[i]),
                "pivot": round(s["pivot"], 4), **tr,
            })
    return pd.DataFrame(rows)


# ────────────────────────────────────────────────────────────
# 業績（EPS の履歴）
# ────────────────────────────────────────────────────────────

def fetch_eps(tickers: list, path: str) -> dict:
    """{ticker: [[決算日, EPS or None], ...]}。取得済みはキャッシュから"""
    try:
        with open(path, encoding="utf-8") as f:
            cache = json.load(f)
    except (FileNotFoundError, ValueError):
        cache = {}
    todo = [t for t in tickers if t not in cache]
    log.info(f"EPS の履歴: 対象 {len(tickers)} 件 / 取得 {len(todo)} 件")
    streak = cooldowns = 0
    for k, t in enumerate(todo, 1):
        try:
            ed = yf.Ticker(t).get_earnings_dates(limit=100)
        except Exception as exc:
            streak += 1
            log.debug(f"  {t}: 失敗 {exc}")
            if streak >= fundamentals.FAIL_STREAK_MAX:
                cooldowns += 1
                if cooldowns > 6:
                    log.warning("失敗が続くため中断します（もう一度実行すると続きから取得します）")
                    break
                time.sleep(fundamentals.COOLDOWN_SEC * cooldowns)
                streak = 0
            continue
        streak = 0
        pts = []
        if isinstance(ed, pd.DataFrame) and "Reported EPS" in ed.columns:
            for ts, rep in ed["Reported EPS"].items():
                pts.append([ts.date().isoformat(), float(rep) if fundamentals._ok(rep) else None])
        cache[t] = sorted(pts, key=lambda x: x[0])
        if k % 100 == 0:
            log.info(f"  {k}/{len(todo)}")
            _save(cache, path)
        time.sleep(0.1)
    _save(cache, path)
    return cache


def _save(cache: dict, path: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(cache, f, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def attach_eps(ev: pd.DataFrame, eps: dict | None) -> pd.DataFrame:
    """各候補に、その日時点の EPS の判定（ok / ng / bad / none）と次の決算までの日数を付ける"""
    st, ed, e0 = [], [], []
    memo = {}
    for t, d in zip(ev["ticker"], ev["date"]):
        hist = (eps or {}).get(t)
        if not hist:
            st.append("none"), ed.append(None), e0.append(None)
            continue
        past = [(pd.Timestamp(x).date(), v) for x, v in hist if x < d and v is not None]
        nxt = next((x for x, _ in hist if x >= d), None)
        ed.append((pd.Timestamp(nxt) - pd.Timestamp(d)).days if nxt else None)
        key = (t, len(past))
        if key not in memo:
            g = fundamentals.quarterly_yoy(past)
            gr = fundamentals.grade({"eps": g, "rev": []})
            memo[key] = ({"B": "ok", "C": "ng", "D": "bad"}.get(gr, "none"), g[0] if g else None)
        st.append(memo[key][0]), e0.append(memo[key][1])
    ev = ev.copy()
    ev["eps"], ev["earn_days"], ev["eps0"] = st, ed, e0
    return ev


# ────────────────────────────────────────────────────────────
# 集計
# ────────────────────────────────────────────────────────────

def stats(df: pd.DataFrame) -> dict:
    n = len(df)
    if not n:
        return {"件数": 0}
    e = df[df["entered"] == True]  # noqa: E712
    out = {"件数": n, "買えた": f"{len(e) / n:.0%}"}
    if not len(e):
        return out
    r = e["result"]
    win, loss = r[r > 0].sum(), -r[r <= 0].sum()
    out.update({
        "+20%到達": f"{(e['exit'] == 'target').mean():.0%}",
        "損切り":   f"{(e['exit'] == 'stop').mean():.0%}",
        "勝率":     f"{(r > 0).mean():.0%}",
        "平均損益": f"{r.mean():+.2f}%",
        "PF":       f"{win / loss:.2f}" if loss > 0 else "∞",
    })
    return out


def _pf(df: pd.DataFrame) -> float:
    r = df.loc[df["entered"] == True, "result"]  # noqa: E712
    loss = -r[r <= 0].sum()
    return float(r[r > 0].sum() / loss) if loss > 0 else float("nan")


# 採点のしかた（候補の表 → 点数）。業績は検証では ◎ が出ないため、EPS の条件を満たしたら何点にするかで比べる
def _pts_rs(rs):
    return np.select([rs >= 95, rs >= 90, rs >= 85], [15, 10, 5], 0)


def _pts_rsl(x):
    return np.select([x == "lead", x == "nh"], [10, 5], 0)


def _pts_ir(ir):
    return np.select([ir <= 10, ir <= 20], [15, 8], 0)


def variants(ev: pd.DataFrame) -> list[tuple[str, np.ndarray]]:
    s, rs, rsl, ir = ev["p_setup"].to_numpy(), _pts_rs(ev["rs"]), _pts_rsl(ev["rsl"]), _pts_ir(ev["ir"].fillna(99))
    ok = (ev["eps"] == "ok").to_numpy()
    cur = s + rs + rsl + ir
    return [
        ("★現在の配点（業績は EPS の条件で 15 点）", cur + ok * 15),
        ("業績を 30 点に（EPS の条件で ◎ 扱い）", cur + ok * 30),
        ("業績なし", cur),
        ("業種なし", s + rs + rsl + ok * 15),
        ("RS 線なし", s + rs + ir + ok * 15),
        ("RS なし（RS は同点の並べ替えだけ）", s + rsl + ir + ok * 15),
        ("買い場だけ", s),
        ("RS だけ", ev["rs"].to_numpy()),
    ]


def top_picks(ev: pd.DataFrame, score: np.ndarray, n: int = picks.TOP_N, rnd: random.Random | None = None) -> pd.DataFrame:
    """毎回の上位 n 銘柄（REPICK_DAYS 営業日以内に選んだ銘柄は飛ばす）。rnd を渡すとランダムに n 銘柄"""
    d = ev.assign(_s=score)
    last: dict = {}
    out = []
    dates = sorted(d["date"].unique())
    di = {x: k for k, x in enumerate(dates)}
    gap = REPICK_DAYS // STEP
    for x, g in d.groupby("date", sort=True):
        if rnd is not None:
            g = g.sample(frac=1, random_state=rnd.randrange(1 << 30))
        else:
            g = g.sort_values(["_s", "rs"], ascending=False)
        k = 0
        for idx, r in g.iterrows():
            if di[x] - last.get(r["ticker"], -99) < gap:
                continue
            out.append(idx)
            last[r["ticker"]] = di[x]
            k += 1
            if k >= n:
                break
    return ev.loc[out]


def bucket_table(ev: pd.DataFrame, col: str, bins: list, labels: list, name: str) -> list[dict]:
    b = pd.cut(ev[col], bins=bins, labels=labels, right=False)
    return [dict({name: lab}, **stats(ev[b == lab])) for lab in labels]


def report(ev: pd.DataFrame, n_tickers: int, period: str, with_eps: bool) -> str:
    base = ev if not with_eps else ev[(ev["eps"] != "bad") & ~ev["earn_days"].between(0, picks.EARN_DAYS)]
    L = [
        "# 今日の注目（自動採点）の検証",
        "",
        f"- 作成: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC / 期間: 直近 {period} / 銘柄数: {n_tickers} / "
        f"{STEP} 営業日ごとに採点（{ev['date'].min()} 〜 {ev['date'].max()}）",
        f"- 買い方: ピボット（3 か月高値など）を上抜けたら買う（{WAIT_DAYS} 営業日待つ。+5% を超えたら買わない）。"
        f"売り方: -{STOP_PCT}% で損切り、+{TARGET_PCT:.0f}% で利確、どちらも無ければ {HOLD_DAYS} 営業日後",
        "- 「買えた」= 上抜けて実際に買えた割合。勝率・平均損益・PF は買えた分だけで計算。PF = 利益の合計 ÷ 損失の合計",
        "- 業績は EPS だけで判定（売上の過去データが無いため ◎ は出ない）。上場廃止銘柄を含まず、手数料なし",
        "",
        "## 1. 毎回の上位 5 銘柄だけ買った場合",
        "",
        f"同じ銘柄は {REPICK_DAYS} 営業日のあいだ選び直さない。ランダムは候補から 5 銘柄を選ぶのを {RANDOM_RUNS} 回くり返した平均。",
        "",
    ]
    rows = [dict({"選び方": "候補を全部買う"}, **stats(base))]
    rnd_pf, rnd_rows = [], []
    for k in range(RANDOM_RUNS):
        p = top_picks(base, np.zeros(len(base)), rnd=random.Random(k))
        rnd_pf.append(_pf(p))
        rnd_rows.append(p)
    rp = pd.concat(rnd_rows)
    rows.append(dict({"選び方": "ランダムに 5 銘柄"}, **dict(stats(rp), 件数=len(rp) // RANDOM_RUNS)))
    tops = {}
    for name, sc in variants(base):
        if not with_eps and "業績" in name and "なし" not in name and "★" not in name:
            continue
        p = top_picks(base, sc)
        tops[name] = p
        rows.append(dict({"選び方": name}, **stats(p)))
    L.append(bv.to_md(rows))
    L += ["", f"ランダムの PF のばらつき: {np.nanmin(rnd_pf):.2f} 〜 {np.nanmax(rnd_pf):.2f}", ""]

    # 前半・後半で同じ傾向か（たまたまでないか）
    mid = sorted(base["date"].unique())[len(base["date"].unique()) // 2]
    L += ["### 前半・後半に分けた PF", "", f"前半: 〜 {mid} / 後半: {mid} 〜", ""]
    half = []
    for name, p in tops.items():
        half.append({"選び方": name, "前半 PF": f"{_pf(p[p['date'] < mid]):.2f}",
                     "後半 PF": f"{_pf(p[p['date'] >= mid]):.2f}"})
    L.append(bv.to_md(half))

    cur = tops[next(iter(tops))]
    L += ["", "### 年別（★現在の配点の上位 5）", ""]
    L.append(bv.to_md([dict({"年": y}, **stats(g)) for y, g in cur.groupby(cur["date"].str[:4])]))
    L += ["", "### 地合い別（★現在の配点の上位 5）", ""]
    L.append(bv.to_md([dict({"地合い": "良い（S&P500 が上向きの 200 日線より上）"}, **stats(cur[cur["bull"]])),
                       dict({"地合い": "悪い"}, **stats(cur[~cur["bull"]]))]))

    L += ["", "## 2. 点数帯別（候補すべて・★現在の配点）", ""]
    sc = variants(base)[0][1]
    L.append(bv.to_md(bucket_table(base.assign(_s=sc), "_s", [0, 40, 55, 70, 85, 101],
                                   ["0〜39", "40〜54", "55〜69", "70〜84", "85〜"], "点数")))

    L += ["", "## 3. 項目別（候補すべて）", "", "### 買い場", ""]
    L.append(bv.to_md([dict({"買い場": f"{k}（{int(g['p_setup'].iloc[0])} 点）"}, **stats(g))
                       for k, g in base.groupby("setup")]))
    L += ["", "### RS", ""]
    L.append(bv.to_md(bucket_table(base, "rs", [0, 85, 90, 95, 101], ["85 未満", "85〜89", "90〜94", "95〜"], "RS")))
    L += ["", "### RS 線", ""]
    L.append(bv.to_md([dict({"RS 線": lab}, **stats(base[base["rsl"] == k]))
                       for k, lab in (("lead", "先行"), ("nh", "新高値"), ("", "なし"))]))
    L += ["", "### 業種の順位", ""]
    L.append(bv.to_md(bucket_table(base.assign(ir=base["ir"].fillna(999)), "ir", [1, 11, 21, 41, 1000],
                                   ["1〜10", "11〜20", "21〜40", "41〜・不明"], "業種")))
    L += ["", "### 出来高（採点した日、50 日平均比）", ""]
    L.append(bv.to_md(bucket_table(base.assign(vol=base["vol"].fillna(0)), "vol", [0, 70, 100, 150, 1e9],
                                   ["70% 未満", "70〜99%", "100〜149%", "150% 以上"], "出来高")))
    L += ["", "### 地合い", ""]
    L.append(bv.to_md([dict({"地合い": "良い"}, **stats(base[base["bull"]])),
                       dict({"地合い": "悪い"}, **stats(base[~base["bull"]]))]))
    if with_eps:
        L += ["", "### 業績（EPS）", "",
              "ok = EPS +25% 以上で加速（黒字化は 2 期続けて）/ ng = それ以外 / bad = 前年割れ・赤字拡大（対象外）/ none = データなし",
              ""]
        L.append(bv.to_md([dict({"EPS": k}, **stats(ev[ev["eps"] == k])) for k in ("ok", "ng", "bad", "none")]))
        L += ["", "### 決算まで（対象外にしている 14 日以内も含めて）", ""]
        L.append(bv.to_md(bucket_table(ev.assign(earn_days=ev["earn_days"].fillna(999)), "earn_days",
                                       [0, 15, 30, 60, 1000], ["0〜14 日", "15〜29 日", "30〜59 日", "60 日〜・不明"],
                                       "決算まで")))
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    ap = argparse.ArgumentParser(description="今日の注目（自動採点）の検証")
    ap.add_argument("--period", default="10y")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--cache", default=None, help="株価のキャッシュ（backtest_vcp.py と共通の形式）")
    ap.add_argument("--events", default=None, help="候補の採点結果を保存・再利用する CSV")
    ap.add_argument("--eps-cache", default=EPS_CACHE)
    ap.add_argument("--no-eps", action="store_true", help="業績（EPS の履歴）を取得しない")
    ap.add_argument("--sector-cache", default=None,
                    help="業種のキャッシュ（既定は results/sector_cache.json。高値圏の銘柄しか入っていないので、"
                         "--fetch-sectors で全銘柄を取得したファイルを使うのがよい）")
    ap.add_argument("--fetch-sectors", action="store_true", help="--sector-cache に全銘柄の業種を取得してから採点する")
    ap.add_argument("--out", default=REPORT_MD)
    args = ap.parse_args(argv)

    if args.events and os.path.exists(args.events):
        ev = pd.read_csv(args.events, keep_default_na=False, na_values=[""])
        ev["rsl"] = ev["rsl"].fillna("")
        n_tickers, period = ev["ticker"].nunique(), args.period
    else:
        data = bv.load_prices(args.period, args.limit, args.cache)
        n_tickers, period = len(data["close"]), data.get("period", args.period)
        if args.fetch_sectors and args.sector_cache:
            sc = sector_data.load_cache(args.sector_cache) or sector_data.load_cache()
            sector_data.fetch_sectors(list(data["close"]), sc, max_fetch=10**6, max_backfill=0)
            sector_data.save_cache(sc, args.sector_cache)
        ev = candidates(data, args.sector_cache)
        del data
        if args.events:
            ev.to_csv(args.events, index=False)
    log.info(f"候補: {len(ev)} 件 / {ev['ticker'].nunique()} 銘柄")
    eps = None if args.no_eps else fetch_eps(sorted(ev["ticker"].unique()), args.eps_cache)
    ev = attach_eps(ev, eps)
    md = report(ev, n_tickers, period, with_eps=not args.no_eps)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
