#!/usr/bin/env python3
"""
地合い（市場環境）の集計

- 主要指数（S&P500 / NASDAQ総合 / ラッセル2000）と 50日線・200日線の位置関係
- 市場の広がり: 52週新高値・新安値の銘柄数、200日線より上にある銘柄の割合
- 地合いの判定（良好 / 注意 / 悪い）: verdict()
- 買い始めの 3 段階（FTD → 売り抜けが続かない → ブレイクした銘柄が上昇を続ける）: steps()
日々の広がり指標は results/market_breadth.csv に 1 行ずつ追記する（推移を後から見るため）。
"""

import logging
import os

import pandas as pd

import ftd
from market_data import INDEXES, MarketData

log = logging.getLogger(__name__)

BREADTH_CSV  = "results/market_breadth.csv"
HIGH_LOW_PCT = 1.0    # 52週高値（安値）から 1% 以内を「新高値（新安値）」とみなす
WEEKS_52     = 252


def _index_status(close: pd.Series) -> dict:
    c = float(close.iloc[-1])
    ma50s, ma200s = close.rolling(50).mean(), close.rolling(200).mean()
    ma50, ma200 = float(ma50s.iloc[-1]), float(ma200s.iloc[-1])
    return {
        "price":        round(c, 2),
        "chg":          round((c / float(close.iloc[-2]) - 1) * 100, 2),
        "above50":      c > ma50,
        "above200":     c > ma200,
        "ma50_rising":  ma50 > float(ma50s.iloc[-21]),
        "ma200_rising": ma200 > float(ma200s.iloc[-21]),
        "ma50_gt_200":  ma50 > ma200,
        "pct_from_high": round((c / float(close.iloc[-WEEKS_52:].max()) - 1) * 100, 1),
    }


def compute(md: MarketData) -> dict:
    indexes = []
    for sym, name in INDEXES.items():
        s = md.index_close.get(sym)
        if s is not None and len(s) >= 221:
            indexes.append(dict(_index_status(s), symbol=sym, name=name))

    # new_highs_sector.find_near_highs と同じ定義（直近 252 営業日の高値・安値）にそろえる
    nh = nl = n = above = 0
    for s in md.close.values():
        if len(s) < 200:
            continue
        c = float(s.iloc[-1])
        w = s.iloc[-WEEKS_52:]
        hi, lo = float(w.max()), float(w.min())
        if hi <= 0 or lo <= 0:
            continue
        n += 1
        # 小数 1 桁に丸めてから判定（new_highs_sector の Pct_From_52W_High と同じ扱い）
        if round((c - hi) / hi * 100, 1) >= -HIGH_LOW_PCT:
            nh += 1
        elif round((c - lo) / lo * 100, 1) <= HIGH_LOW_PCT:
            nl += 1
        above += c > float(s.iloc[-200:].mean())

    last = [s.index[-1] for s in md.close.values() if len(s)]
    return {
        "date":         max(last).strftime("%Y-%m-%d") if last else "",
        "indexes":      indexes,
        "new_highs":    nh,
        "new_lows":     nl,
        "universe":     n,
        "above200_pct": round(above / n * 100, 1) if n else None,
        "ftd":          _safe(_ftd_status, md),
        "follow":       _safe(_follow_status, md),
    }


def _safe(fn, md):
    try:
        return fn(md)
    except Exception as exc:    # 追加の判定が失敗しても、地合いの表示とスクリーニングは止めない
        log.warning(f"{fn.__name__} に失敗: {exc}")
        return None


def _ftd_status(md) -> dict | None:
    """指数ごとの FTD の状態と、まとめ（ftd.combine）"""
    last = {k: ftd.states(d).iloc[-1] for k, d in (getattr(md, "index_bars", None) or {}).items() if len(d)}
    if not last:
        return None
    idx = {}
    for k, r in last.items():
        has = r["state"] == "confirmed" and pd.notna(r["ftd_date"])
        idx[k] = {"state": r["state"], "day": int(r["day"]), "dist": int(r["dist"]), "failed": bool(r["failed"]),
                  "date": r["ftd_date"].strftime("%Y-%m-%d") if has else None,
                  "low": round(float(r["ftd_low"]), 2) if has else None,
                  "since": int(r["since"]) if has else None}
    c = ftd.combine(last)
    return {"conf": c["conf"], "index": c["index"], "idx": idx}


def _follow_status(md) -> dict | None:
    """最近ブレイクした銘柄のその後（ftd.follow_through）と、トレンドテンプレート通過銘柄の数の増減"""
    from backtest_vcp import trend_template_mask     # 検証と同じ条件（毎日の一覧と同じ 8 条件 + 流動性）
    if not md.close or not md.high:
        return None
    close = pd.DataFrame(md.close).astype("float32")
    # 検証と同じ計算をするのに要るのは直近 1 年半ほど
    close = close.iloc[-340:]
    vol = pd.DataFrame(md.volume).reindex(close.index).astype("float32")
    high = pd.DataFrame(md.high).reindex(close.index).astype("float32")
    ok, _ = trend_template_mask(close, vol)
    ft = ftd.follow_through(close, ftd.breakouts(close, high, ok))
    cnt = ok.sum(axis=1)
    r, p = ft.iloc[-1], ft.iloc[-6]
    num = lambda v: round(float(v), 1) if pd.notna(v) else None     # noqa: E731
    return {"n": int(r["n"]), "up": int(r["up"]), "up_pct": num(r["up_pct"]), "gain": num(r["gain"]),
            "prev_pct": num(p["up_pct"]), "count": int(cnt.iloc[-1]), "count_prev": int(cnt.iloc[-11])}


# 地合いの判定
GOOD, CAUTION, BAD = "good", "caution", "bad"


def verdict(env: dict | None) -> dict | None:
    """
    地合いを 良好 / 注意 / 悪い の 3 段階で判定する。

    軸は「S&P500 が上向きの 200 日線より上か」。過去 10 年の検証（backtest_vcp.py）で、
    この状態のときのブレイクは平均 +0.7%、それ以外は -0.2% と差が出た。
      悪い: S&P500 が 200 日線の下
      良好: S&P500 が 200 日線の上 かつ 200 日線が上向き、さらに補助の 3 条件のうち 2 つ以上
      注意: それ以外（200 日線の上だが、上昇の勢い・市場の広がりが弱い）
    返り値: {"level": GOOD/CAUTION/BAD, "checks": [(今の状態の説明, 合否, 主条件か), ...]}
    """
    if not env:
        return None
    sp = next((ix for ix in env.get("indexes", []) if ix.get("symbol") == "^GSPC"), None)
    if sp is None:
        return None
    nh, nl = env.get("new_highs", 0), env.get("new_lows", 0)
    a200 = env.get("above200_pct")
    # (合格時の文言, 不合格時の文言, 合否, 主条件か)
    raw = [
        ("S&P500 が200日線の上", "S&P500 が200日線の下", bool(sp["above200"]), True),
        ("S&P500 の200日線が上向き", "S&P500 の200日線が下向き", bool(sp["ma200_rising"]), True),
        ("S&P500 が50日線の上", "S&P500 が50日線の下", bool(sp["above50"]), False),
        ("52週新高値が新安値より多い", "52週新安値が新高値以上", nh > nl, False),
        ("200日線より上の銘柄が半数以上", "200日線より上の銘柄が半数未満",
         a200 is not None and a200 >= 50, False),
    ]
    checks = [(yes if ok else no, ok, core) for yes, no, ok, core in raw]
    if not sp["above200"]:
        level = BAD
    elif sp["ma200_rising"] and sum(ok for _, ok, core in checks if not core) >= 2:
        level = GOOD
    else:
        level = CAUTION
    return {"level": level, "checks": checks}


# 買い始めの 3 段階: ① FTD → ② 売り抜けが続かない → ③ ブレイクした銘柄が上昇を続ける（最も重要）
DIST_WARN, DIST_BAD = 3, 5     # FTD 後の売り抜け日がこの日数で「注意」「続いている」
CONFIRM_DAYS        = 5        # FTD からこの営業日数までは、売り抜けが出ないか様子を見る
FOLLOW_OK           = 50.0     # 最近ブレイクした銘柄のうち、上昇を続けている割合（%）
FOLLOW_MIN_N        = 10       # これより少なければ判定しない


def _md(s: str) -> str:
    return f"{int(s[5:7])}/{int(s[8:10])}"


def steps(env: dict | None) -> list[dict]:
    """3 段階の今の状態 [{"k", "title", "st": ok / wait / ng / na, "head", "text"}]。データが無ければ空"""
    f, fo = (env or {}).get("ftd"), (env or {}).get("follow")
    if not f and not fo:
        return []
    out = []
    if f:
        parts = []
        for sym, x in f["idx"].items():
            if x["date"]:
                t = f"{_md(x['date'])} に FTD（{x['since']}日経過）" if x["since"] else f"{_md(x['date'])} に FTD（当日）"
            elif x["state"] == "confirmed":
                t = "上昇中"
            elif x["state"] == "rally":
                t = f"反発 {x['day']}日目" + ("" if x["day"] >= ftd.FTD_MIN_DAY else f"（{ftd.FTD_MIN_DAY}日目から FTD を判定）")
            else:
                t = "調整中"
            if x["failed"] and x["state"] != "confirmed":
                t += "・前の FTD は失敗"
            parts.append(f"{INDEXES.get(sym, sym)}: {t}")
        conf = f["conf"]
        rally = any(x["state"] == "rally" for x in f["idx"].values())
        out.append({"k": "ftd", "title": "FTD（上昇の確認）", "st": "ok" if conf else "wait" if rally else "ng",
                    "head": "出ている" if conf else "反発を確認中" if rally else "まだ", "text": " ／ ".join(parts)})
        x = f["idx"].get(f["index"]) if conf else None
        if not x:
            d = {"st": "na", "head": "FTD 待ち", "text": "FTD が出てから数えます"}
        else:
            n, s = x["dist"], x["since"]
            t = f"直近{ftd.DIST_WINDOW}日の売り抜け日 {n}日（{INDEXES.get(f['index'], '')}）"
            if n >= DIST_BAD:
                d = {"st": "ng", "head": "続いている", "text": t}
            elif n >= DIST_WARN:
                d = {"st": "wait", "head": "増えている", "text": t}
            elif s is not None and s < CONFIRM_DAYS:
                d = {"st": "wait", "head": "様子見", "text": f"{t}・FTD から{CONFIRM_DAYS}日は様子を見る"}
            else:
                d = {"st": "ok", "head": "少ない", "text": t}
        out.append(dict({"k": "dist", "title": "売り抜けが続かない"}, **d))
    if fo:
        span = f"{ftd.BRK_FROM}〜{ftd.BRK_TO}日前にブレイクした{fo['n']}銘柄"
        more = f"・通過銘柄 {fo['count_prev']}→{fo['count']}（10日前比）"
        if fo["n"] < FOLLOW_MIN_N or fo["up_pct"] is None:
            d = {"st": "na", "head": "判定できない", "text": f"{span}（{FOLLOW_MIN_N}銘柄から判定）{more}"}
        else:
            good = fo["up_pct"] >= FOLLOW_OK
            d = {"st": "ok" if good else "ng", "head": f"{fo['up_pct']:.0f}%" + ("" if good else "だけ"),
                 "text": f"{span}のうち {fo['up']}・平均 {fo['gain']:+.1f}%"
                         + (f"・5日前は {fo['prev_pct']:.0f}%" if fo.get("prev_pct") is not None else "") + more}
        out.append(dict({"k": "follow", "title": "ブレイク後も上昇が続く"}, **d))
    return out


def record(env: dict, path: str = BREADTH_CSV) -> dict | None:
    """今日の広がり指標を CSV に追記（同じ日付は上書き）し、前回の行を返す"""
    if not env.get("date"):
        return None
    row = {k: env[k] for k in ("date", "new_highs", "new_lows", "above200_pct", "universe")}
    v = verdict(env)
    row["regime"] = v["level"] if v else ""      # LINE 通知などで使う
    try:
        df = pd.read_csv(path, dtype={"date": str})
    except (FileNotFoundError, ValueError):
        df = pd.DataFrame(columns=list(row))
    df = df[df["date"] != row["date"]]
    prev = df.sort_values("date").iloc[-1].to_dict() if len(df) else None
    new = pd.DataFrame([row])
    df = (pd.concat([df, new], ignore_index=True) if len(df) else new).sort_values("date")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    df.to_csv(path, index=False)
    return prev


def previous(env: dict, path: str = BREADTH_CSV) -> dict | None:
    """記録済み CSV から、env の日付より前の直近行（前回比の表示用）"""
    try:
        df = pd.read_csv(path, dtype={"date": str})
    except (FileNotFoundError, ValueError):
        return None
    df = df[df["date"] < env.get("date", "")].sort_values("date")
    return df.iloc[-1].to_dict() if len(df) else None
