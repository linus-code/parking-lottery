# -*- coding: utf-8 -*-
"""探针 2：t1/t2 用「100 类联合计数」还是「fen×jiao 乘积」？

理论背景（本探针的动机）
----
映射 g = t1*1000 + t2*10 + (t3//10) 意味着格空间 1000 格 = 一个 (t1) 块。
窗口宽度：top1000 201 格 / top3000 601 / top6000 1201 / top20000 4001。

K>=6000 时窗口 >= 1201 格 > 1000，即**完整覆盖所有 100 个 (t2, t3//10) 组合**，
t2/t3 被完全平均，窗口概率几乎只由「t1 取哪个值」决定。
=> 模型的全部有效信息量 ≈ t1 的 100 类边缘分布。

所以唯一能改进的地方是 t1（和 t2）这 100 个数的估计方式。

现行：combo[t] = fen[t//10] * jiao[t%10]（强行独立）
备选：joint[t]  = 直接对 two_digits 的 100 个取值计数 + 贝叶斯收缩

已实测 fen 与 jiao 明显不独立（χ²(df=81)：174.71 / 182.10 / 104.45，临界 103.0）。
独立假设下 combo 会低估对角线、高估远离对角线的组合——这可能正好抹掉信号。
"""
import datetime as dt
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
import build_model as B

KEYS = B.KEYS
TIERS = (1000, 3000, 6000, 20000)


def trailing_idx(days, end_idx, years=2):
    end = dt.date(*map(int, days[end_idx].split("-")))
    try:
        start = end.replace(year=end.year - years)
    except ValueError:
        start = end.replace(year=end.year - years, day=28)
    return [i for i, d in enumerate(days[:end_idx + 1])
            if dt.date(*map(int, d.split("-"))) >= start]


def est_product(idxs, pk, lam=B.DECAY_LAMBDA):
    """现行方式：fen × jiao（100 类 = 10×10 乘积）。"""
    fen = [0.0] * 10
    jiao = [0.0] * 10
    sw = 0.0
    for i in idxs:
        t = B.two_digits_cents(pk[i])
        fen[t // 10] += 1.0
        jiao[t % 10] += 1.0
        sw += 1.0
    fen = B.bayes_shrink(fen, sw, lam)
    jiao = B.bayes_shrink(jiao, sw, lam)
    return np.array([fen[t // 10] * jiao[t % 10] for t in range(100)])


def est_joint(idxs, pk, lam=B.ALPHA_SCALE if hasattr(B, "ALPHA_SCALE") else None):
    """100 类联合计数 + 同样强度的收缩。"""
    cnt = [0.0] * 100
    sw = 0.0
    for i in idxs:
        t = B.two_digits_cents(pk[i])
        cnt[t] += 1.0
        sw += 1.0
    total_w = sw + B.DECAY_LAMBDA
    return np.array([(c + B.DECAY_LAMBDA * 0.01) / total_w for c in cnt])


def est_joint_mix(idxs, pk, w=0.5):
    """乘积与联合的凸组合（w = 联合权重）。"""
    a = est_product(idxs, pk)
    b = est_joint(idxs, pk)
    return w * b + (1.0 - w) * a


def grid_p(p1, p2, p3):
    g3 = p3.reshape(10, 10).sum(axis=1)
    return np.einsum("i,j,k->ijk", p1, p2, g3).reshape(-1)


def window_sums(P, h):
    n = P.size
    tri = np.concatenate([P, P, P])
    pre = np.concatenate([[0.0], np.cumsum(tri)])
    i = np.arange(n)
    return pre[i + n + h + 1] - pre[i + n - h]


def run(estimators, days, prices, start_after=260):
    """estimators: dict name -> fn(idxs, pk) -> 100 数组（顺序 = KEYS）"""
    names = list(estimators.keys())
    hits = {nm: {k: 0 for k in TIERS} for nm in names}
    n_test = 0
    for t in range(start_after, len(days)):
        idxs = trailing_idx(days, t - 1)
        if len(idxs) < 120:
            continue
        x = (B.two_digits_cents(prices[KEYS[0]][t]) * 10000
             + B.two_digits_cents(prices[KEYS[1]][t]) * 100
             + B.two_digits_cents(prices[KEYS[2]][t]))
        off = None
        for nm in names:
            fn = estimators[nm]
            try:
                ps = [fn(idxs, prices[k]) for k in KEYS]
            except Exception as e:
                print("  estimator %s failed at day %d: %s" % (nm, t, e))
                raise
            if off is None:
                cnt = [0.0] * 10
                sw = 0.0
                for i in idxs:
                    tt = B.two_digits_cents(prices[KEYS[2]][i])
                    cnt[tt % 10] += 1.0
                    sw += 1.0
                off = B.bayes_shrink(cnt, sw, B.DECAY_LAMBDA)
            j = int(np.argmax(off))
            P = grid_p(ps[0], ps[1], ps[2])
            for k in TIERS:
                W = window_sums(P, B.window_half_width(k))
                n = int(np.argmax(W))
                num = n * 10 + j
                d = abs(x - num)
                if min(d, B.RING_SIZE - d) <= k:
                    hits[nm][k] += 1
        n_test += 1
    return hits, n_test


def main():
    data, srcname = B.load_csv()
    days, prices = B.align_common(data)
    print("data %d days %s..%s" % (len(days), days[0], days[-1]))

    ests = {
        "product": est_product,
        "joint": est_joint,
        "mix50": lambda i, p: est_joint_mix(i, p, 0.5),
    }
    hits, n = run(ests, days, prices)
    print("\nn_test = %d" % n)
    print("%-10s %s" % ("est", "  ".join("top%-6d" % k for k in TIERS)))
    for nm in ests:
        row = "  ".join("%-9s" % ("%d (%.2fx)" % (hits[nm][k], hits[nm][k] / (n * (2 * k + 1) / 1e6)))
                        for k in TIERS)
        print("%-10s %s" % (nm, row))


if __name__ == "__main__":
    main()
