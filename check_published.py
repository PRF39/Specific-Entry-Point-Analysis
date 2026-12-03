#!/usr/bin/env python3
"""
その日の結果がすでにサイトに公開済みかを調べる（GitHub Actions の最初に呼ぶ）

同じ日に何回起動されても（外部タイマーの設定ミス・手動実行の重複など）、分析・公開・LINE 通知は 1 回だけにする。
公開済みのサイトの prices.json に書いた「取引日」と「コードの版（results/ 以外の最後のコミット）」が
今と同じなら skip=true を出す。

  - コードを変えた（push した）あとは版が変わるので、同じ日でも実行する
  - 前回の実行が公開の手前で失敗していたら、サイトの取引日が古いままなので実行する
  - 手動実行で force にチェックを入れると、常に実行する

環境変数: FORCE（"true" で強制実行）, CODE_SHA, GITHUB_REPOSITORY, GITHUB_OUTPUT
"""

import json
import os
import time
from urllib.request import urlopen

import yfinance as yf


def latest_market_date() -> str:
    """S&P500 の最新の取引日（YYYY-MM-DD）。取れなければ空文字"""
    try:
        s = yf.download("^GSPC", period="5d", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
        return s.index[-1].strftime("%Y-%m-%d") if len(s) else ""
    except Exception as exc:
        print(f"取引日を取得できません: {exc}")
        return ""


def published() -> dict:
    owner, repo = os.environ["GITHUB_REPOSITORY"].split("/")
    url = f"https://{owner.lower()}.github.io/{repo}/prices.json?t={int(time.time())}"   # CDN のキャッシュを避ける
    try:
        with urlopen(url, timeout=20) as r:
            return json.load(r)
    except Exception as exc:
        print(f"公開中の prices.json を読めません: {exc}")
        return {}


def main() -> bool:
    if os.environ.get("FORCE", "").lower() == "true":
        print("force が指定されたので実行します")
        return False
    live = published()
    latest = latest_market_date()
    code = os.environ.get("CODE_SHA", "")
    print(f"公開中: 取引日 {live.get('date')} / 版 {str(live.get('code'))[:7]}  "
          f"今: 取引日 {latest} / 版 {code[:7]}")
    return bool(latest) and live.get("date") == latest and live.get("code") == code


if __name__ == "__main__":
    skip = main()
    print("→ 公開済みなので今回は省略します" if skip else "→ 実行します")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"skip={'true' if skip else 'false'}\n")
