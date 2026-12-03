#!/usr/bin/env python3
"""
VCP の買い場（本日ブレイク・直近ブレイク・ブレイク待ち）を LINE に通知する

前回のスクリーニング結果と比べて新しく該当した銘柄があるとき、
または地合いが変わった日（良くなった日・悪くなった日）に送る（どちらも無い日は送らない）。
LINE Notify は 2025 年 3 月で終了したため、LINE 公式アカウントの Messaging API で自分宛てに送る。

環境変数（GitHub の Secrets に登録）
  LINE_CHANNEL_ACCESS_TOKEN  Messaging API のチャネルアクセストークン（長期）
  LINE_USER_ID               送り先（自分）のユーザー ID（U から始まる 33 文字）

    python notify_line.py            # 送信（環境変数が無ければ何もしない）
    python notify_line.py --dry-run  # 送らずに本文を表示
    python notify_line.py --always   # 新規が無くても送る（動作確認用）
"""

import glob
import json
import os
import sys
import urllib.error
import urllib.request

import pandas as pd

PUSH_URL   = "https://api.line.me/v2/bot/message/push"
MAX_ROWS   = 12      # 1 グループに載せる最大銘柄数
MAX_CHARS  = 4800    # LINE のテキストは 5000 文字まで

BREADTH_CSV = "results/market_breadth.csv"
REGIME_TEXT = {
    "good":    "地合い ◎良好（買い向き）",
    "caution": "地合い △注意（新規買いは少なめに）",
    "bad":     "地合い ✕悪い（新規の買いは見送り推奨）",
}

REGIME_RANK = {"bad": 0, "caution": 1, "good": 2}
REGIME_SHORT = {"bad": "✕悪い", "caution": "△注意", "good": "◎良好"}

# 通知するグループ（VCP_Status のキー → 表示）。ブレイク後の「本日 → 直近」は同じグループとして扱う
GROUPS = [
    ("ブレイク",     "🟢", ("breakout", "recent_breakout")),
    ("ブレイク待ち", "🔵", ("near_pivot",)),
]


def dated_results(results_dir: str = "results") -> list[str]:
    files = glob.glob(os.path.join(results_dir, "screening_[0-9]*.csv"))
    return sorted(f for f in files if os.path.basename(f)[10:18].isdigit())


def _group_of(status) -> str | None:
    for name, _, keys in GROUPS:
        if status in keys:
            return name
    return None


def _load(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    if "VCP_Status" not in df.columns:
        df["VCP_Status"] = None
    return df


def site_url() -> str:
    """GitHub Actions 上ならリポジトリ名から Pages の URL を作る"""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repo:
        return ""
    owner, name = repo.split("/", 1)
    return f"https://{owner.lower()}.github.io/{name}/"


def regime_line(date: str, path: str = BREADTH_CSV) -> str:
    """market_breadth.csv に記録した、その日の地合いの判定"""
    try:
        df = pd.read_csv(path, dtype={"date": str})
    except (FileNotFoundError, ValueError):
        return ""
    if "regime" not in df.columns:
        return ""
    row = df[df["date"] == f"{date[:4]}-{date[4:6]}-{date[6:]}"]
    if row.empty or not isinstance(row["regime"].iloc[-1], str):
        return ""
    return REGIME_TEXT.get(row["regime"].iloc[-1], "")


def regime_change(date: str, path: str = BREADTH_CSV) -> tuple[str, str] | None:
    """その日に地合いが変わっていれば (前の判定, その日の判定)。前の判定は、その日より前で最後に記録した日"""
    try:
        df = pd.read_csv(path, dtype={"date": str})
    except (FileNotFoundError, ValueError):
        return None
    if "regime" not in df.columns:
        return None
    d = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    df = df[df["regime"].isin(list(REGIME_RANK))]
    cur, before = df[df["date"] == d], df[df["date"] < d]
    if cur.empty or before.empty:
        return None
    a, b = before["regime"].iloc[-1], cur["regime"].iloc[-1]
    return (a, b) if a != b else None


def _line(r, new: bool) -> str:
    t = str(r["Ticker"])
    pp = r.get("Pivot_Pct")
    if pd.isna(pp):
        pos = ""
    elif pp < 0:
        pos = f"あと{-pp:.1f}%"
    else:
        pos = f"ピボット+{pp:.1f}%"
    days = r.get("Breakout_Days_Ago")
    when = "" if pd.isna(days) else ("本日" if int(days) == 0 else f"{int(days)}日前")
    bv = r.get("Breakout_Vol_Pct")
    vol = "" if pd.isna(bv) or not when else f" 出来高{int(bv)}%"
    lead = " RS線先行" if str(r.get("RS_Line_Lead")).lower() == "true" else ""
    ir = r.get("Industry_Rank")
    ind = "" if ir is None or pd.isna(ir) else f" 業種#{int(ir)}"   # 新高値の業種ランキングの順位
    parts = [x for x in (when, pos) if x]
    return f"{'🆕' if new else '・'}{t} ${r['Price']:.2f} {' '.join(parts)}{vol} RS{r['RS_Rank']:.0f}{lead}{ind}"


def build_message(today_csv: str, prev_csv: str | None) -> tuple[str, int, str]:
    """返り値: (本文, 新規の銘柄数, 地合いの変化 "改善" / "悪化" / "")"""
    df = _load(today_csv)
    prev = {}
    if prev_csv:
        p = _load(prev_csv)
        prev = {str(t): _group_of(s) for t, s in zip(p["Ticker"], p["VCP_Status"])}

    d = os.path.basename(today_csv)[10:18]
    lines = [f"📈 VCP 買い場 {d[:4]}/{d[4:6]}/{d[6:]}（米国市場の終値）"]
    breadth = os.path.join(os.path.dirname(today_csv), "market_breadth.csv")
    ch = regime_change(d, breadth)
    chg = ""
    if ch:
        a, b = REGIME_SHORT[ch[0]], REGIME_SHORT[ch[1]]
        if REGIME_RANK[ch[1]] > REGIME_RANK[ch[0]]:
            chg = "改善"
            lines.append(f"🌤 地合いが良くなりました：{a} → {b}")
        else:
            chg = "悪化"
            lines.append(f"🌧 地合いが悪くなりました：{a} → {b}")
            lines.append("　" + ("新規の買いは見送り。" if ch[1] == "bad" else "新規の買いは少なめに。")
                         + "保有株の損切りラインを確認")
    rg = regime_line(d, breadth)
    if rg:
        lines.append(rg)
    n_new = 0
    for name, icon, keys in GROUPS:
        g = df[df["VCP_Status"].isin(keys)].copy()
        if g.empty:
            continue
        g["_new"] = [prev.get(str(t)) != name for t in g["Ticker"]]
        n_new += int(g["_new"].sum())
        # 新規 → ピボットに近い順
        g["_dist"] = g["Pivot_Pct"].abs()
        g = g.sort_values(["_new", "_dist"], ascending=[False, True])
        lines.append("")
        lines.append(f"{icon}{name} {len(g)}銘柄")
        lines += [_line(r, r["_new"]) for _, r in g.head(MAX_ROWS).iterrows()]
        if len(g) > MAX_ROWS:
            lines.append(f"  ほか {len(g) - MAX_ROWS} 銘柄")

    url = site_url()
    if url:
        lines += ["", url]
    text = "\n".join(lines)
    if len(text) > MAX_CHARS:
        text = text[: MAX_CHARS - 1] + "…"
    return text, n_new, chg


def push(token: str, user_id: str, text: str) -> None:
    body = json.dumps({"to": user_id, "messages": [{"type": "text", "text": text}]}).encode("utf-8")
    req = urllib.request.Request(PUSH_URL, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        resp.read()


def main(argv: list[str]) -> int:
    dry, always = "--dry-run" in argv, "--always" in argv
    files = dated_results()
    if not files:
        print("スクリーニング結果がありません")
        return 0
    today_csv = files[-1]
    prev_csv = files[-2] if len(files) >= 2 else None
    text, n_new, chg = build_message(today_csv, prev_csv)
    note = f"新規 {n_new} 銘柄" + (f"・地合いが{chg}" if chg else "")

    if dry:
        print(text)
        print(f"\n（{note}）")
        return 0
    if n_new == 0 and not chg and not always:
        print("新しく該当した銘柄も地合いの変化も無いので通知しません")
        return 0

    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
    user_id = os.environ.get("LINE_USER_ID", "").strip()
    if not token or not user_id:
        print("LINE_CHANNEL_ACCESS_TOKEN / LINE_USER_ID が未設定のため通知しません")
        return 0
    try:
        push(token, user_id, text)
    except urllib.error.HTTPError as exc:
        # 401 = トークンが違う、400 = ユーザー ID が違う / 友だち追加していない、429 = 月の上限
        print(f"LINE への送信に失敗しました: HTTP {exc.code} {exc.read().decode('utf-8', 'ignore')}")
        return 1
    except urllib.error.URLError as exc:
        print(f"LINE への送信に失敗しました: {exc}")
        return 1
    print(f"LINE に通知しました（{note}）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
