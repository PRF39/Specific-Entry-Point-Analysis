#!/usr/bin/env python3
"""
vcp.py・RS 線（screening.rs_line）・地合いの判定（market_env.verdict）・業種の順位のテスト（ネットワーク不要・合成データ）

    python test_vcp.py

上昇トレンドのあとに 20% → 10% → 5% と収縮し、最後に 1% ほどのもみ合いをするベースを作り、
「ブレイク待ち」「本日ブレイク」「出来高不足のブレイク」「VCP なし」を判定できるか確かめる。
"""

import sys
from datetime import date

import numpy as np
import pandas as pd

import earnings
import ftd
import fundamentals
import market_data
import market_env
import new_highs_sector
import notify_line
import picks
import report_html
import screening
import sector_data
import themes
import vcp
from screening import rs_line


def _path(points):
    """[(日数, 到達価格), ...] を直線でつないだ終値の列"""
    out = [points[0][1]]
    for days, px in points[1:]:
        out += list(np.linspace(out[-1], px, days + 1)[1:])
    return out


def make(closes, vols):
    idx = pd.bdate_range("2024-01-01", periods=len(closes))
    c = pd.Series(closes, index=idx, dtype="float64")
    return c, c * 1.005, c * 0.995, pd.Series(vols, index=idx, dtype="float64")


# 上昇 → 最高値 100 → 80（-20%）→ 97 → 88（-9%）→ 95 → 91（-4%）→ 94 付近でもみ合い
BASE = _path([(0, 50), (150, 100), (10, 80), (10, 97), (8, 88), (8, 95), (5, 91), (5, 94)])
BASE += [93.8, 94.0, 93.7, 93.9, 93.8]
VOL_NORMAL, VOL_DRY = 1_000_000, 400_000


def base_series():
    vols = [VOL_NORMAL] * (len(BASE) - 5) + [VOL_DRY] * 5    # 直近 5 日は出来高が枯渇
    return BASE[:], vols


def check(name, cond, detail=""):
    print(("[OK] " if cond else "[NG] ") + name + (f"  {detail}" if detail else ""))
    return cond


def main():
    ok = True

    # 1. ブレイク待ち
    c, v = base_series()
    r = vcp.analyze(*make(c, v))
    ok &= check("ブレイク待ち", r and r["status"] == vcp.NEAR, str(r))
    d = r["depths"] if r else []
    ok &= check("収縮は 4 回（最後のもみ合いを含む）で小さくなっている",
                len(d) == 4 and all(d[i] > d[i + 1] for i in range(3)), str(d))
    ok &= check("ピボットは最後のもみ合いの高値（約 94.5）", r and 94 <= r["pivot"] <= 95, str(r and r["pivot"]))
    ok &= check("条件 4 つすべて合格", r and r["checks"]["period"] and r["checks"]["shrink"]
                and r["checks"]["dryup"] and r["checks"]["depth"], str(r and r["checks"]))
    pivot = r["pivot"]

    # 2. 本日ブレイク（ピボット超え + 出来高 2 倍）
    c, v = base_series()
    r = vcp.analyze(*make(c + [pivot * 1.02], v + [2_000_000]))
    ok &= check("本日ブレイク", r and r["status"] == vcp.BREAKOUT, str(r))
    ok &= check("ブレイク日の出来高比が出る", r and r["breakout_vol_pct"] and r["breakout_vol_pct"] >= 140,
                str(r and r["breakout_vol_pct"]))

    ok &= check("本日ブレイクは 0 日前", r and r["breakout_days"] == 0, str(r and r["breakout_days"]))

    # 2b. 直近ブレイク（2 日前にブレイクし、今もピボット +3%）
    c, v = base_series()
    r = vcp.analyze(*make(c + [pivot * 1.02, pivot * 1.03, pivot * 1.03], v + [2_000_000, 900_000, 900_000]))
    ok &= check("直近ブレイク（2日前）", r and r["status"] == vcp.RECENT and r["breakout_days"] == 2, str(r))

    # 2c. ブレイク後に +5% を超えて上昇 → 買い場を過ぎた
    r = vcp.analyze(*make(c + [pivot * 1.02, pivot * 1.06, pivot * 1.09], v + [2_000_000, 900_000, 900_000]))
    ok &= check("ブレイク後 +5%超", r and r["status"] == vcp.EXTENDED, str(r))

    # 2d. ブレイク後にピボットを割り込んだ → だましの可能性
    r = vcp.analyze(*make(c + [pivot * 1.02, pivot * 0.99, pivot * 0.97], v + [2_000_000, 900_000, 900_000]))
    ok &= check("ピボット割れ", r and r["status"] == vcp.FAILED, str(r))

    # 2e. 6 日以上前のブレイクは対象外
    r = vcp.analyze(*make(c + [pivot * 1.02] + [pivot * 1.03] * 6, v + [2_000_000] + [900_000] * 6))
    ok &= check("6日以上前のブレイクは直近ブレイクにしない",
                r and r["status"] not in (vcp.RECENT, vcp.BREAKOUT), str(r))

    # 3. 出来高不足のブレイク
    c, v = base_series()
    r = vcp.analyze(*make(c + [pivot * 1.02], v + [700_000]))
    ok &= check("出来高不足のブレイク", r and r["status"] == vcp.LOWVOL_BREAKOUT, str(r))

    # 4. 出来高が枯れていなければブレイク待ちにならない
    c, _ = base_series()
    r = vcp.analyze(*make(c, [VOL_NORMAL] * len(c)))
    ok &= check("出来高が枯渇していない → 該当なし", r and r["status"] == vcp.NONE
                and r["checks"]["dryup"] is False, str(r))

    # 5. 一本調子の上昇（ベースなし）
    c = _path([(0, 50), (200, 100)])
    r = vcp.analyze(*make(c, [VOL_NORMAL] * len(c)))
    ok &= check("ベースなし → 該当なし", r and r["status"] == vcp.NONE, str(r))

    # 6. CSV 用の文字列
    ok &= check("checks_str", vcp.checks_str({"period": True, "shrink": False, "dryup": True,
                                               "depth": True, "volume": None}) == "1011-")

    # 7. RS 線（株価 ÷ S&P500）
    idx = pd.bdate_range("2024-01-01", periods=300)
    up = pd.Series(np.linspace(50, 100, 300), index=idx)
    flat = pd.Series(100.0, index=idx)
    r = rs_line(up, flat)
    ok &= check("株価も RS 線も新高値 → 新高値（先行ではない）",
                r["RS_Line_New_High"] and not r["RS_Line_Lead"], str(r))

    # 株価は高値 100 から 95 に下げたが、指数はそれ以上に下げた → RS 線だけ新高値（先行）
    px = pd.Series(list(np.linspace(50, 100, 280)) + list(np.linspace(100, 95, 20)), index=idx)
    bench = pd.Series([100.0] * 280 + list(np.linspace(100, 85, 20)), index=idx)
    r = rs_line(px, bench)
    ok &= check("RS 線だけ新高値 → 先行", r["RS_Line_New_High"] and r["RS_Line_Lead"], str(r))

    r = rs_line(px, flat)
    ok &= check("RS 線が高値から下げている → 該当なし",
                not r["RS_Line_New_High"] and r["RS_Line_Pct_From_High"] < 0, str(r))
    ok &= check("指数が無ければ空", rs_line(px, None)["RS_Line_New_High"] is None)

    # 8. 地合いの判定（良好 / 注意 / 悪い）
    def env(above200=True, rising=True, above50=True, nh=100, nl=20, a200=60.0):
        return {"indexes": [{"symbol": "^GSPC", "above200": above200, "ma200_rising": rising,
                             "above50": above50}],
                "new_highs": nh, "new_lows": nl, "above200_pct": a200}
    ok &= check("地合い 良好", market_env.verdict(env())["level"] == market_env.GOOD)
    ok &= check("地合い 悪い（S&P500 が200日線の下）",
                market_env.verdict(env(above200=False))["level"] == market_env.BAD)
    ok &= check("地合い 注意（200日線が下向き）",
                market_env.verdict(env(rising=False))["level"] == market_env.CAUTION)
    ok &= check("地合い 注意（補助条件が 1 つだけ）",
                market_env.verdict(env(above50=False, nl=200))["level"] == market_env.CAUTION)
    ok &= check("指数が無ければ判定しない", market_env.verdict({"indexes": []}) is None)

    # 9. 業種の順位（新高値の業種別ランキングと同じ順。未取得・SPAC は順位に含めない）
    ind = pd.DataFrame({"Industry": ["Shell Companies", "Semiconductors", "Unknown", "Biotechnology", None]})
    rk = new_highs_sector.industry_ranks(ind)
    ok &= check("業種の順位", rk == {"Semiconductors": 1, "Biotechnology": 2}, str(rk))
    ok &= check("業種ランキングが無ければ空", new_highs_sector.industry_ranks(None) == {})

    # 10. SPAC の判定（社名 または 業種キャッシュの Shell Companies）
    tk = pd.DataFrame({"symbol": ["ABCD", "CEPO", "AAPL", "ACQ"],
                       "name": ["Apex Acquisition Corp. - Class A Ordinary Shares",
                                "Cantor Equity Partners I, Inc. - Class A Ordinary Shares",
                                "Apple Inc. - Common Stock",
                                "Acquired Sales Corp. - Common Stock"]})
    sp = market_data.spac_symbols(tk, cache={"CEPO": {"industry": "Shell Companies"},
                                             "AAPL": {"industry": "Consumer Electronics"}})
    ok &= check("SPAC の判定（社名・業種）", sp == {"ABCD", "CEPO"}, str(sp))

    # 11. テーマ（事業説明のキーワードから。冒頭の社名は無視し、いちばん先に出てくるキーワードで決める）
    cases = [
        ("Software - Infrastructure", "Palo Alto Networks, Inc. provides cybersecurity solutions worldwide.",
         "サイバーセキュリティ"),
        ("Software - Infrastructure", "Okta, Inc. operates as an identity partner in the United States.",
         "サイバーセキュリティ"),
        ("Software - Application", "DocuSign, Inc. provides electronic signature solution. The company offers "
         "AI-powered tools.", "業務SaaS"),
        ("Biotechnology", "Spyre Therapeutics, Inc. develops therapeutics for inflammatory bowel disease.",
         "免疫・炎症"),
        ("Medical Devices", "Glaukos Corporation develops therapies for glaucoma and retinal disease.", "眼科"),
        # 半導体・電機・航空防衛・金融（キーワードの回数で選ぶ。原子力は 1 回、暗号資産・量子は 2 回で優先）
        ("Aerospace & Defense", "Lockheed Martin Corporation, a security and aerospace company, provides defense "
         "systems, missiles and fire control for the military.", "防衛"),
        ("Utilities - Independent Power Producers", "Talen Energy Corporation operates power plants and data "
         "center infrastructure, including the Susquehanna nuclear plant.", "原子力・ウラン"),
        ("Capital Markets", "Interactive Brokers Group, Inc. operates an automated brokerage and online trading "
         "platform for stocks, options and crypto.", "オンライン証券・取引"),
        ("Computer Hardware", "Western Digital Corporation makes data storage devices, hard disk drives and storage "
         "platforms. It collaborates on quantum computing research.", "メモリ・ストレージ"),
        ("Electrical Equipment & Parts", "Vertiv Holdings Co provides critical digital infrastructure, thermal "
         "management and liquid cooling for data centers.", "データセンター電力・冷却"),
        # 消費・医療サービス・不動産など（小売は店の形、医療保険は保険を先に選ぶ）
        ("Discount Stores", "Costco Wholesale Corporation operates membership warehouses. It offers dry groceries, "
         "candies, frozen foods, fresh foods and consumer electronics.", "ディスカウント・量販"),
        ("Healthcare Plans", "UnitedHealth Group Incorporated operates health care services through Optum: care "
         "delivery, physicians, pharmacy; and UnitedHealthcare health benefit plans.", "医療保険・メディケア"),
        ("REIT - Healthcare Facilities", "Welltower Inc. focuses on rental housing for aging seniors and older "
         "adults, at the intersection of housing and hospitality.", "医療・高齢者施設"),
        ("Specialty Chemicals", "Linde plc is an industrial gases company. It offers oxygen, nitrogen, argon and "
         "hydrogen.", "産業ガス"),
        ("Residential Construction", "Cavco Industries, Inc. produces manufactured homes, modular homes and park "
         "model RVs.", "住宅・リフォーム"),
        ("Banks - Regional", "First Bank provides cybersecurity training.", ""),     # 対象外の業種
        ("Biotechnology", "", ""),                                                     # 説明が未取得
    ]
    got = [themes.classify(i, s) for i, s, _ in cases]
    ok &= check("テーマの分類", got == [x for _, _, x in cases], str(got))
    ok &= check("キャッシュのエントリからテーマ",
                sector_data.theme_of({"industry": "Software - Infrastructure",
                                      "summary": "Zscaler, Inc. operates as a cloud security company."})
                == "サイバーセキュリティ" and sector_data.theme_of(None) == "")

    # 12. テーマ別ランキングの順位（テーマなしは除く）
    tdf = pd.DataFrame({"Theme": ["サイバーセキュリティ", "", "眼科"]})
    ok &= check("テーマの順位", new_highs_sector.theme_ranks(tdf) == {"サイバーセキュリティ": 1, "眼科": 2},
                str(new_highs_sector.theme_ranks(tdf)))

    # 13. 保有銘柄の判定用の株価（直近 1 日の終値・高値・安値・前日比）
    idx = pd.bdate_range("2026-11-25", periods=3)
    pp = report_html.prices_payload(
        {"AAA": pd.Series([100.0, 98.0, 102.9], index=idx), "BBB": pd.Series([0.5], index=idx[:1])},
        {"AAA": pd.Series([101.0, 99.0, 104.0], index=idx)}, {})
    ok &= check("保有銘柄用の株価", pp["date"] == "2026-11-27" and list(pp["p"]) == ["AAA"]
                and pp["p"]["AAA"] == [102.9, 104.0, 102.9, 5.0, None, None, None, None], str(pp))

    # 14. 決算日: 取り直す条件・次の決算日の選び方・今後の決算日の一覧
    from datetime import date as _date
    td = _date(2026, 12, 3)
    ok &= check("決算日を取り直す条件", [
        earnings.needs_fetch(None, td),
        earnings.needs_fetch({"date": "2027-02-17", "fetched": "2026-12-01"}, td),   # 2 日前に取得・先の予定 → 不要
        earnings.needs_fetch({"date": "2027-02-17", "fetched": "2026-11-25"}, td),   # 8 日前 → 取り直す
        earnings.needs_fetch({"date": "2026-12-01", "fetched": "2026-12-02"}, td),   # 決算日を過ぎた・昨日取得 → 待つ
        earnings.needs_fetch({"date": None, "fetched": "2026-11-30"}, td),           # 予定なし・3 日前 → 取り直す
    ] == [True, False, True, False, True])
    ok &= check("次の決算日", earnings._next_date({"Earnings Date": [_date(2027, 2, 17), _date(2027, 2, 21)]}, td)
                == _date(2027, 2, 17) and earnings._next_date(None, td) is None)
    ok &= check("今後の決算日の一覧", earnings.upcoming(
        {"A": {"date": "2026-12-10", "fetched": "x"}, "B": {"date": "2026-11-01", "fetched": "x"},
         "C": {"date": None, "fetched": "x"}}, td) == {"A": "2026-12-10"})

    # 15. 地合いが変わった日の判定（LINE 通知。良くなった日・悪くなった日）
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        bp = os.path.join(tmp, "market_breadth.csv")
        pd.DataFrame({"date": ["2026-11-28", "2026-11-30", "2026-12-01", "2026-12-02"],
                      "regime": ["caution", "bad", "caution", "caution"]}).to_csv(bp, index=False)
        got = [notify_line.regime_change(d, bp) for d in ("20261130", "20261201", "20261202", "20261128")]
    ok &= check("地合いの変化", got == [("caution", "bad"), ("bad", "caution"), None, None], str(got))

    # 18. 拡大チャートのデータ（日付の差・高値/安値/終値・出来高を詰めて、戻すと元の値）
    idx = pd.bdate_range("2026-01-05", periods=260)
    cs = pd.Series(np.linspace(50.0, 110.0, 260), index=idx)
    big = report_html.big_chart_payload(cs, cs + 1.0, (cs - 1.0).iloc[:-1], pd.Series(1000.0, index=idx))
    B = report_html._B32
    def ints(s, w):          # ブラウザ側 decN と同じ戻し方
        out = []
        for i in range(0, len(s), w):
            n = 0
            for ch in s[i:i + w]:
                n = n * 32 + B.index(ch)
            out.append(n)
        return out
    span = big["hi"] - big["lo"]
    cc = [big["lo"] + n / 32767 * span for n in ints(big["c"], 3)]
    ll = [big["lo"] + n / 32767 * span for n in ints(big["l"], 3)]
    gaps = ints(big["dd"], 2)
    ok &= check("拡大チャートのデータ", len(cc) == report_html.BIG_DAYS and abs(cc[-1] - 110.0) < 0.01
                and abs(ll[-1] - 110.0) < 0.01                       # 安値が無い日は終値で埋める
                and big["d0"] == idx[-252].strftime("%Y-%m-%d") and set(gaps) == {1, 3}
                and big["v"][-3:] == "vvv" and "m200" in big, str({k: big[k] for k in ("d0", "lo", "hi", "vx")}))

    # 16. 50日線（保有銘柄の売りの目安）とミニチャートの日付
    idx = pd.bdate_range("2026-06-01", periods=60)
    cs = pd.Series(np.arange(1.0, 61.0), index=idx)
    pp = report_html.prices_payload({"A": cs}, {}, {})
    ok &= check("保有銘柄用の 50日線", pp["p"]["A"][4] == 35.5, str(pp["p"]["A"]))
    dts = report_html.chart_dates({"A": cs, "B": cs.iloc[:-1]}, days=5)
    ch = report_html.chart_payload(cs, days=5, ma200=False)
    ok &= check("ミニチャートの日付", dts == [d.strftime("%Y-%m-%d") for d in idx[-25:]]
                and ch["e"] == dts[-1] and "m200" not in ch, str(dts))

    # 17. 最後の日の価格が空欄（Yahoo の確定待ち）→ 1 時間足の最後の値で終値・高値・安値を補う
    di = pd.DatetimeIndex(["2026-11-30", "2026-12-01"])
    cl = {"A": pd.Series([10.0, 11.0], index=di)}
    vo = {"A": pd.Series([100.0, 120.0], index=di)}
    hi = {"A": pd.Series([10.5, 11.5], index=di, dtype="float32")}
    lw = {"A": pd.Series([9.5, 10.5], index=di, dtype="float32")}
    hr = pd.DatetimeIndex(["2026-12-01 20:30", "2026-12-02 14:30", "2026-12-02 20:30"], tz="UTC")
    hourly = {"A": pd.DataFrame({"Close": [11.0, 11.8, 12.1], "High": [11.2, 12.4, 12.3],
                                 "Low": [10.9, 11.6, 11.9]}, index=hr)}
    n = market_data.fill_last_close({"A": (pd.Timestamp("2026-12-02"), 90.0)}, cl, vo, hi, lw, hourly=hourly)
    ok &= check("未確定の終値を 1 時間足で補う", n == 1 and cl["A"].index[-1] == pd.Timestamp("2026-12-02")
                and cl["A"].iloc[-1] == 12.1 and abs(hi["A"].iloc[-1] - 12.4) < 1e-4
                and abs(lw["A"].iloc[-1] - 11.6) < 1e-4 and vo["A"].iloc[-1] == 90.0, str(cl["A"].tolist()))

    # 18. 業績: 前年同期比（330〜400 日前の決算と比べる）・黒字化・赤字拡大
    D = date.fromisoformat
    pts = [(D("2026-11-05"), 0.38), (D("2026-08-06"), 0.29), (D("2026-05-07"), 0.25), (D("2026-02-10"), 0.28),
           (D("2025-10-30"), 0.27), (D("2025-07-31"), 0.21), (D("2025-05-08"), 0.16), (D("2025-02-06"), 0.19)]
    g = fundamentals.quarterly_yoy(pts)
    ok &= check("EPS の前年同期比", g == [40.7, 38.1, 56.2], str(g))
    g2 = fundamentals.quarterly_yoy([(D("2026-11-05"), 0.1), (D("2025-11-04"), -0.2),
                                     (D("2026-08-05"), -0.3), (D("2025-08-06"), -0.1)])
    ok &= check("黒字化・赤字拡大", g2 == ["turn", "lossw"], str(g2))
    ok &= check("前年同期が無ければ止める", fundamentals.quarterly_yoy([(D("2026-11-05"), 1.0)]) == [])

    # 19. 業績の判定（◎○△✕）
    G = fundamentals.grade
    gs = [G({"eps": [41, 38], "rev": [39]}), G({"eps": [41, 50], "rev": [39]}),
          G({"eps": [41, 38], "rev": [9]}), G({"eps": [11, 8], "rev": [10]}),
          G({"eps": [5], "rev": [-2]}), G({"eps": ["turn", "turn"], "rev": [20]}), G({"eps": ["turn", "loss"], "rev": [20]}),
          G({"eps": ["lossw"], "rev": [30]}), G({"eps": [], "rev": []}), G(None)]
    ok &= check("業績の判定", gs == ["A", "B", "B", "C", "D", "A", "B", "D", None, None], str(gs))

    # 20. 業績の取り直し: 14 日たった・決算日を過ぎた（発表後に 1 回、その後は 2 日おき）
    T = D("2026-12-04")
    nf = fundamentals.needs_fetch
    ok &= check("業績の取り直し", [nf(None, T), nf({"fetched": "2026-12-01", "next": "2027-02-09"}, T),
                                  nf({"fetched": "2026-11-18", "next": "2027-02-09"}, T),
                                  nf({"fetched": "2026-11-30", "next": "2026-12-02"}, T),
                                  nf({"fetched": "2026-12-03", "next": "2026-12-02"}, T),
                                  nf({"fetched": "2026-12-02", "next": "2026-12-01"}, T)]
                == [True, False, True, True, False, True])

    # 21. 今日の注目: 3 か月高値・値幅・出来高 → 採点、対象外（決算が近い・業績✕・伸びすぎ）
    idx = pd.bdate_range("2026-06-01", periods=80)
    c = pd.Series(np.r_[np.linspace(50, 100, 60), np.full(17, 96.0), [97.0, 98.0, 101.0]], index=idx)
    v = pd.Series(np.r_[np.full(79, 1000.0), [2500.0]], index=idx)
    sc = picks.setup_columns(c, c * 1.01, c * 0.99, v)
    ok &= check("3か月高値・出来高", sc["High_3M"] == 101.0 and sc["High_3M_Pct"] == 0.0 and sc["Volume_Pct"] == 250,
                str(sc))
    base = {"Ticker": "A", "Price": 101.0, "RS_Rank": 96, "RS_Line_Lead": True, "Industry_Rank": 3,
            "Fund_Grade": "A", "Earnings_Date": "2027-02-01", **sc}
    s1 = picks.score(base, T)
    ok &= check("採点（満点）", bool(s1) and s1["score"] == 90 and s1["entry"] == 101.0 and s1["limit"] == 106.05
                and s1["stop"] == 93.43, str(s1))
    ok &= check("対象外", [picks.score(dict(base, Earnings_Date="2026-12-10"), T),
                           picks.score(dict(base, Fund_Grade="D"), T),
                           picks.score(dict(base, High_3M_Pct=8.0), T)] == [None, None, None])
    vb = dict(base, VCP_Status="near_pivot", Pivot=105.0, Pivot_Pct=-3.8, High_3M_Pct=-20.0, Fund_Grade="B",
              RS_Line_Lead=False, RS_Line_New_High="True", Industry_Rank=15, RS_Rank=91)
    s2 = picks.score(vb, T)
    ok &= check("採点（ブレイク待ち）", bool(s2) and s2["score"] == 25 + 10 + 5 + 8 + 15 and s2["pivot"] == 105.0
                and s2["entry"] == 105.0, str(s2))
    tp = picks.top([vb, base, dict(base, Ticker="B", Fund_Grade="D")], T)
    ok &= check("上位の並び", [x["t"] for x in tp] == ["A", "A"] and tp[0]["score"] == 90, str(tp))

    # 22. 業績・注目度の列 → HTML（古い CSV の列なしでも動く）
    row = pd.Series({"Fund_Grade": "A", "EPS_Growth": "turn", "EPS_Growth_Prev": 38.1, "EPS_Growth_Prev2": None,
                     "Revenue_Growth": 39.2, "EPS_Est_Growth": float("nan"), "Revenue_Est_Growth": 37.8,
                     "Pick_Score": 78.0})
    ff = screening._fund_fields(row)
    ok &= check("業績の列 → HTML", ff == {"fg": 3, "fe": ["turn", 38.1, None], "fr": 39.2, "fee": None,
                                          "fre": 37.8, "ps": 78} and screening._fund_fields(pd.Series({"A": 1})) == {},
                str(ff))
    ph = screening.picks_html([dict(s1, t="A"), dict(s2, t="B")], {"A": "Alpha"}, "caution")
    ok &= check("今日の注目の HTML", "Alpha" in ph and "$101.00" in ph and "$105.00 を上抜けたら" in ph
                and "1銘柄まで" in ph and screening.picks_html([], {}) == "")

    # 23. 事業説明が空の銘柄は取り直す（取れなかった銘柄は 14 日おき）
    t0 = date(2026, 12, 5)
    nf = [sector_data._needs_fetch(e, t0) for e in (
        {"sector": "Technology", "industry": "Software - Infrastructure", "summary": "Palo Alto Networks ..."},
        {"sector": "Technology", "industry": "Software - Infrastructure", "summary": ""},
        {"sector": "Technology", "industry": "Software - Infrastructure", "summary": "", "checked": "2026-12-01"},
        {"sector": "Technology", "industry": "Software - Infrastructure", "summary": "", "checked": "2026-11-01"},
        {"sector": "Technology"},
        {"sector": None, "checked": "2026-12-01"},
        None)]
    ok &= check("事業説明が空なら取り直す", nf == [0, 1, 0, 1, 1, 0, 2], str(nf))

    # 24. 売りのサイン用の株価: 20日線・出来高の 50 日平均比・15 日の上昇率
    idx = pd.bdate_range("2026-06-01", periods=60)
    cs = pd.Series(np.r_[np.full(44, 100.0), np.linspace(100, 130, 16)], index=idx)
    vs = pd.Series(np.r_[np.full(59, 1000.0), [2000.0]], index=idx)
    q = report_html.prices_payload({"A": cs}, {}, {}, volume={"A": vs})["p"]["A"]
    ok &= check("売りのサイン用の株価", q[5] == round(float(cs.iloc[-20:].mean()), 2) and q[6] == 200 and q[7] == 30.0,
                str(q))

    # 25. 何回目のベースか（下げ 8% 以上・5 週間以上のもみ合いを上抜けるたびに 1 回。前のベースの安値割れで数え直し）
    def ser(pts):
        v = _path(pts)
        return pd.Series(v, index=pd.bdate_range("2024-01-01", periods=len(v)))
    down = [(0, 30), (250, 50)]                          # ステージ 2 の上昇（押しなし）
    run1 = [(30, 70), (10, 63), (30, 69), (10, 80)]      # 1 回目: 70 → 63（−10%）→ 40 日後に上抜け
    run2 = [(20, 72), (30, 79), (10, 90)]                # 2 回目: 80 → 72（−10%）→ 上抜け
    bc = [vcp.base_count(ser(down + run1)), vcp.base_count(ser(down + run1 + run2)),
          vcp.base_count(ser(down + run1 + run2 + [(15, 80)])),          # 3 回目を形成中
          vcp.base_count(ser(down + run1 + [(20, 60), (30, 79), (10, 90)])),   # 前のベースの安値（63）割れ → 1 回目
          vcp.base_count(ser([(0, 100), (100, 99)]))]                    # データ不足
    ok &= check("ベースの回数", bc == [1, 2, 3, 1, None], str(bc))

    # 26. 今日の注目の答え合わせ: 上抜け待ち・買えず・損切り・利確・保有中
    c = np.array([95.0, 96, 97, 101, 102, 103, 104, 105])
    lt = picks.live_trade
    got = [lt(c, c + 1, c - 1, 0, 120.0)["state"],                      # 待っている途中
           lt(c, c + 1, c - 1, 0, 90.0)["state"],                       # 選んだ日に +5% 超
           lt(c, c + 1, c - 1, 0, 100.0),                               # 上抜けて保有中
           lt(np.array([100.0, 101, 90]), np.array([100.0, 101, 91]), np.array([100.0, 100, 89]), 0, 100.0)["state"],
           lt(np.array([100.0, 110, 121]), np.array([100.0, 111, 125]), np.array([100.0, 109, 118]), 0, 100.0)["state"]]
    ok &= check("答え合わせの売買", got == ["wait", "skip", {"state": "open", "result": 5.0, "entry": 100.0},
                                            "stop", "target"], str(got))
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        idx = pd.bdate_range("2026-11-02", periods=30)
        row = {"Ticker": "A", "Price": 100.0, "RS_Rank": 96, "Fund_Grade": "A", "Industry_Rank": 3,
               "High_3M": 100.0, "High_3M_Pct": 0.0, "Range_10D_Pct": 5.0, "Volume_Pct": 150, "Pick_Score": 70}
        pd.DataFrame([row, dict(row, Ticker="B", Pick_Score=40, RS_Rank=85)]).to_csv(
            os.path.join(td, f"screening_{idx[5]:%Y%m%d}.csv"), index=False)
        pd.DataFrame([dict(row, Ticker="C")]).to_csv(os.path.join(td, f"screening_{idx[29]:%Y%m%d}.csv"), index=False)
        ca = pd.Series(np.r_[np.full(6, 100.0), np.linspace(101, 110, 24)], index=idx)
        cb = pd.Series(np.r_[np.full(6, 100.0), np.full(24, 90.0)], index=idx)
        tr = picks.track({"A": ca, "B": cb}, {}, {}, before=f"{idx[29]:%Y%m%d}", results_dir=td)
        stt = {g: picks.track_stats(v) for g, v in tr["groups"].items()}
        ok &= check("答え合わせの集計", len(tr["days"]) == 1 and [x["t"] for x in tr["days"][0]["picks"]] == ["A", "B"]
                    and stt["top"]["n"] == 2 and stt["hi"]["n"] == 1 and stt["hi"]["avg"] == 10.0
                    and stt["top"]["avg"] == 1.25 and stt["top"]["win"] == 50, str(stt))
        th = screening.track_html(tr)
        ok &= check("答え合わせの HTML", "保有中 +10.0%" in th and "損切り -7.5%" in th
                    and screening.track_html(None) == "", th[:300])
    ph = screening.picks_html([dict(s2, t="B", score=40)], {})
    ok &= check("目安未満", 'class="pk-lo"' in ph and 'class="pk-lo"' not in screening.picks_html([dict(s1, t="A")], {}))

    # ── FTD・売り抜け日・3 段階 ──
    def bars(chg, vol):
        c = 100 * np.cumprod(1 + np.array(chg) / 100)
        return pd.DataFrame({"Close": c, "Low": c * 0.998, "Volume": vol}, index=pd.bdate_range("2026-01-01", periods=len(c)))
    dn = [0, -4, -4, -4]                                        # 調整入り（-8% 以上）
    s = ftd.states(bars(dn + [1, 0.1, 0.1, 2], [10, 10, 10, 10, 10, 10, 10, 12]))
    ok &= check("FTD: 反発 4 日目・出来高増", list(s["state"].iloc[-5:]) == ["correction", "rally", "rally", "rally", "confirmed"]
                and s["since"].iloc[-1] == 0, str(s["state"].tolist()))
    s = ftd.states(bars(dn + [1, 0.1, 2, 0.1], [10, 10, 10, 10, 10, 10, 12, 10]))
    ok &= check("FTD: 3 日目は認めない", s["state"].iloc[-1] == "rally" and s["day"].iloc[-1] == 4)
    s = ftd.states(bars(dn + [1, 0.1, 0.1, 2], [10] * 8))
    ok &= check("FTD: 出来高が増えなければ認めない", s["state"].iloc[-1] == "rally")
    s = ftd.states(bars(dn + [1, 0.1, -3, 1], [10] * 8))
    ok &= check("FTD: 安値を割ったら数え直し", s["day"].iloc[-2] == 0 and s["day"].iloc[-1] == 1, str(s["day"].tolist()))
    s = ftd.states(bars(dn + [1, 0.1, 0.1, 2, -0.5, -0.5, -3], [10] * 7 + [12, 13, 12, 11]))
    ok &= check("売り抜け日と FTD の失敗", list(s["dist"].iloc[-4:-1]) == [0, 1, 1] and s["state"].iloc[-1] == "correction"
                and bool(s["failed"].iloc[-1]), str(s[["state", "dist", "failed"]].tail(4)))
    i = pd.bdate_range("2026-01-01", periods=100)
    c = pd.DataFrame({"A": [10.0] * 80 + [11 + .1 * k for k in range(20)], "B": [10.0] * 80 + [11.0] + [9.0] * 19}, index=i)
    ft = ftd.follow_through(c, ftd.breakouts(c, c, pd.DataFrame(True, index=i, columns=c.columns)))
    ok &= check("ブレイクの継続", ft["n"].iloc[83:86].tolist() == [0, 0, 2] and ft["up_pct"].iloc[-1] == 50, str(ft.iloc[-1].to_dict()))
    fx = lambda **k: dict({"state": "confirmed", "day": 0, "dist": 1, "failed": False, "date": "2026-12-01",  # noqa: E731
                           "low": 1.0, "since": 10}, **k)
    fo = {"n": 20, "up": 12, "up_pct": 60.0, "gain": 2.0, "prev_pct": 40.0, "count": 50, "count_prev": 30}
    st = lambda f, o=fo: [x["st"] for x in market_env.steps({"ftd": f, "follow": o})]  # noqa: E731
    on = lambda x: {"conf": True, "index": "^GSPC", "idx": {"^GSPC": x}}               # noqa: E731
    off = {"conf": False, "index": None, "idx": {"^GSPC": fx(state="rally", day=2, date=None, since=None, failed=True)}}
    got = [st(on(fx())), st(on(fx(since=1))), st(on(fx(dist=5))), st(off, dict(fo, up_pct=30.0)), st(off, dict(fo, n=3)),
           market_env.steps({}), market_env.steps(None)]
    ok &= check("3 段階の判定", got == [["ok", "ok", "ok"], ["ok", "wait", "ok"], ["ok", "ng", "ok"], ["wait", "na", "ng"],
                                        ["wait", "na", "na"], [], []], str(got))
    ok &= check("3 段階の HTML", "前の FTD は失敗" in report_html.steps_html({"ftd": off, "follow": fo})
                and report_html.steps_html({}) == "")

    # ── 4 項目ランク ──
    up = pd.Series(np.linspace(50, 100, 400))
    r = {"Price": 100.0, "52W_Low": 45.0, "Pct_From_52W_High": -2.0, "RS_Rank": 91.0, "Base_Count": 1, "Fund_Grade": "A",
         "VCP_Status": "near_pivot", "RS_Line_New_High": True}
    a, b = screening.f4_ranks(r, up), screening.f4_ranks({"RS_Rank": 81.0, "Fund_Grade": None, "VCP_Status": float("nan")}, None)
    ok &= check("4 項目ランク", a == {"f4": [4, 4, 4, 4], "fs": 20} and b == {"f4": [1, 1, None, None], "fs": 3}, f"{a} {b}")

    print("\nすべて合格" if ok else "\n失敗あり")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
