# -*- coding: utf-8 -*-
"""探针 3：直接优化 t1（海尔智家 two_digits）的预测分布，用对数损失打分。

为什么可以只看 t1
----------------
映射 g = t1*1000 + u，u = t2*10 + (t3//10) ∈ [0,1000)。
模型里 t2/t3 与 t1 独立，故 P(g) = p1[t1] * q(u)，q 与 t1 无关。
窗口宽 2h+1：top1000 201 / top3000 601 / top6000 1201 / top20000 4001 格。
只要窗口宽 >= 1000，任何窗口都**完整覆盖某个 t1 块内全部 1000 个 u**，
所以「块内选哪个 u」对概率无影响，唯一决策 = 选哪个 t1 块。

=> 模型对 K>=6000 的全部预测力 = p1 的 100 维分布。

用对数损失而非命中计数选模型：930 天命中只有 18 次，抽样误差极大；
对数损失用满 930 个样本，方差低一个数量级。

评估口径必须严格样本外：第 t 天用 days[:t] 的最近 2 年估 p1，再算 -log p1[actual]。
"""
import datetime as dt
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
import build_model as B

KEYS = B.KEYS


def window_idx(days, end_idx, years):
    end = dt.date(*map(int, days[end_idx].split("-")))
    y = int(years)
    frac = years - y
    try:
        start = end.replace(year=end.year - y)
    except ValueError:
        start = end.replace(year=end.year - y, day=28)
    if frac > 0:
        start = start - dt.timedelta(days=int(round(365 * frac)))
    return [i for i, d in enumerate(days[:end_idx + 1])
            if dt.date(*map(int, d.split("-"))) >= start]


def shrink_prod(idxs, pk, lam):
    fen = np.zeros(10)
    jiao = np.zeros(10)
    for i in idxs:
        t = B.two_digits_cents(pk[i])
        fen[t // 10] += 1.0
        jiao[t % 10] += 1.0
    n = float(len(idxs))
    fen = (fen + lam / 10.0) / (n + lam)
    jiao = (jiao + lam / 10.0) / (n + lam)
    return np.outer(fen, jiao).reshape(-1), fen, jiao


def main():
    data, src = B.load_csv()
    days, prices = B.align_common(data)
    pk = prices[KEYS[0]]
    print("data %d days %s..%s" % (len(days), days[0], days[-1]))

    rows = []
    for t in range(260, len(days)):
        rows.append(t)
    print("test days = %d" % len(rows))

    # ---- 网格：lookback x lambda ----
    print("\n=== 对数损失（越低越好）· t1 边缘分布 ===")
    print("%-8s %-6s %8s %8s %8s" % ("lookback", "lam", "logloss", "acc@1", "acc@3"))
    best = None
    for years in (1.0, 1.5, 2.0, 3.0, 4.0):
        for lam in (0.0, 10.0, 30.0, 60.0, 120.0, 240.0, 480.0):
            ll = 0.0
            acc1 = 0
            acc3 = 0
            cnt = 0
            for t in rows:
                idxs = window_idx(days, t - 1, years)
                if len(idxs) < 60:
                    continue
                p1, fen, jiao = shrink_prod(idxs, pk, lam)
                a = B.two_digits_cents(pk[t])
                pr = max(p1[a], 1e-12)
                ll += -math.log(pr)
                top = np.argsort(-p1)
                if top[0] == a:
                    acc1 += 1
                if a in top[:3]:
                    acc3 += 1
                cnt += 1
            ll /= cnt
            if best is None or ll < best[0]:
                best = (ll, years, lam)
            print("%-8.1f %-6.0f %8.4f %8.3f %8.3f" % (years, lam, ll, acc1 / cnt, acc3 / cnt))
    print("\n最优：lookback=%.1f 年  lam=%.0f  logloss=%.4f" % (best[1], best[2], best[0]))

    # 均匀基准
    ll_u = -math.log(1.0 / 100.0)
    print("均匀分布基准 logloss = %.4f（即「无信息」）" % ll_u)
    print("最优相对提升 = %.2f%%" % (100 * (ll_u - best[0]) / ll_u))


if __name__ == "__main__":
    main()
