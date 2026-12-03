#!/usr/bin/env python3
"""
vcp.py・RS 線（screening.rs_line）・地合いの判定（market_env.verdict）・業種の順位のテスト（ネットワーク不要・合成データ）

    python test_vcp.py

上昇トレンドのあとに 20% → 10% → 5% と収縮し、最後に 1% ほどのもみ合いをするベースを作り、
「ブレイク待ち」「本日ブレイク」「出来高不足のブレイク」「VCP なし」を判定できるか確かめる。
"""

import sys

import numpy as np
import pandas as pd

import earnings
import market_data
import market_env
import new_highs_sector
import notify_line
import report_html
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
                and pp["p"]["AAA"] == [102.9, 104.0, 102.9, 5.0, None], str(pp))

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

    print("\nすべて合格" if ok else "\n失敗あり")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
