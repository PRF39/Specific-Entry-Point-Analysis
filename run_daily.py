#!/usr/bin/env python3
"""
毎日の実行（GitHub Actions から呼ぶ）

株価を 1 回だけ取得し、トレンドテンプレート（screening.py）と
52週新高値セクター分析（new_highs_sector.py）の両方で使う。
"""

import logging
from datetime import datetime

import market_data
import market_env
import new_highs_sector
import report_html as rh
import screening

log = logging.getLogger(__name__)


def main():
    md = market_data.load()
    if not md.close:
        raise SystemExit("株価を 1 銘柄も取得できませんでした")

    env = market_env.compute(md)
    # ファイルの日付は米国市場の取引日（実行が UTC の日付をまたいでもずれない）
    date_str = rh.market_date(md.close).replace("-", "") or datetime.utcnow().strftime("%Y%m%d")
    log.info(f"取引日: {date_str} / 新高値 {env['new_highs']} ・ 新安値 {env['new_lows']}")

    screening.main(md, env, date_str)
    new_highs_sector.main(md, env, date_str)

    # 前回比の表示は記録前の CSV を参照するので、HTML を作った後に今日の分を記録する
    market_env.record(env)


if __name__ == "__main__":
    main()
