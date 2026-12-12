# -*- coding: utf-8 -*-
"""探针：价格水平条件（level conditioning）是否比现行边缘分布更有预测力。

背景
----
现行模型只估「角位」与「分位」的边缘分布（2 年窗口 + 贝叶斯收缩），完全不看
当前价格水平。但下一日收盘价 ≈ 今日价 × (1+r)，r 很小；若 |r| 相对 0.1 元的
档位不可忽略，则「角位」的取值范围其实被今日价强烈约束。

这个信号与已证伪的 Δ 条件模型（条件于「涨跌前后两位」）完全不同：
它是条件于**价格水平**，不是条件于涨跌。

方法：同一批 walk-forward 日、同一套窗口逻辑，仅替换 P 的估计方式，比较命中数。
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


def marginal_p(idxs, pk, lam=B.DECAY_LAMBDA):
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


def level_p(idxs, pk, n_grid=2001, span=6.0):
    """由「今日价 + 历史日收益分布」推出下一日 two_digits 的分布。"""
    p0 = float(pk[idxs[-1]])
    rets = []
    for a, b in zip(idxs, idxs[1:]):
        if pk[a] > 0 and pk[b] > 0:
            rets.append(math.log(pk[b] / float(pk[a])))
    if len(rets) < 30:
        return None
    mu = sum(rets) / len(rets)
    var = sum((r - mu) ** 2 for r in rets) / (len(rets) - 1)
    sd = math.sqrt(var)
    if sd <= 0:
        return None
    out = np.zeros(100)
    zs = np.linspace(-span, span, n_grid)
    w = np.exp(-0.5 * zs * zs)
    w = w / w.sum()
    rs = mu + sd * zs
    cents = np.rint(p0 * np.exp(rs)).astype(np.int64)
    idx = cents % 100
    np.add.at(out, idx, w)
    return out


def offset_p(idxs, pk, lam=B.DECAY_LAMBDA):
    cnt = [0.0] * 10
    sw = 0.0
    for i in idxs:
        t = B.two_digits_cents(pk[i])
        cnt[t % 10] += 1.0
        sw += 1.0
    return B.bayes_shrink(cnt, sw, lam)


def grid_p(p1, p2, p3):
    """g = t1*1000 + t2*10 + (t3//10) 的 1e5 概率数组（与生产 build_grid_p 等价）。"""
    g3 = p3.reshape(10, 10).sum(axis=1)
    return np.einsum("i,j,k->ijk", p1, p2, g3).reshape(-1)


def window_sums(P, h):
    n = P.size
    tri = np.concatenate([P, P, P])
    pre = np.concatenate([[0.0], np.cumsum(tri)])
    i = np.arange(n)
    return pre[i + n + h + 1] - pre[i + n - h]


def run(estimator, days, prices, k_list=TIERS, start_after=260):
    hits = {k: 0 for k in k_list}
    n_test = 0
    maxblk = []
    for t in range(start_after, len(days)):
        idxs = trailing_idx(days, t - 1)
        if len(idxs) < 120:
            continue
        ps = []
        ok = True
        for key in KEYS:
            q = estimator(idxs, prices[key])
            if q is None:
                ok = False
                break
            ps.append(q)
        if not ok:
            continue
        P = grid_p(ps[0], ps[1], ps[2])
        off = offset_p(idxs, prices[KEYS[2]])
        j = int(np.argmax(off))
        x = (B.two_digits_cents(prices[KEYS[0]][t]) * 10000
             + B.two_digits_cents(prices[KEYS[1]][t]) * 100
             + B.two_digits_cents(prices[KEYS[2]][t]))
        maxblk.append(float(ps[0].max()))
        for k in k_list:
            h = B.window_half_width(k)
            W = window_sums(P, h)
            n = int(np.argmax(W))
            num = n * 10 + j
            d = abs(x - num)
            if min(d, B.RING_SIZE - d) <= k:
                hits[k] += 1
        n_test += 1
    return hits, n_test, maxblk


def main():
    data, srcname = B.load_csv()
    days, prices = B.align_common(data)
    print("data %d days  %s .. %s  src=%s" % (len(days), days[0], days[-1], srcname))

    # 诊断：日收益波动 vs 0.1 元档位宽度
    for key in KEYS:
        pk = prices[key]
        rs = []
        for a, b in zip(pk, pk[1:]):
            if a > 0 and b > 0:
                rs.append(math.log(b / float(a)))
        mu = sum(rs) / len(rs)
        sd = math.sqrt(sum((r - mu) ** 2 for r in rs) / (len(rs) - 1))
        p_now = pk[-1] / 100.0
        print("  %-12s price %7.2f  sigma_daily %.4f  -> sigma_price %.3f yuan (=%.1f 档位)"
              % (key, p_now, sd, sd * p_now, sd * p_now / 0.1))

    print("\n--- marginal (现行) ---")
    h1, n1, mb1 = run(marginal_p, days, prices)
    print("  n=%d  " % n1 + "  ".join("top%d=%d" % (k, h1[k]) for k in TIERS))

    print("\n--- level (价格水平条件) ---")
    h2, n2, mb2 = run(level_p, days, prices)
    print("  n=%d  " % n2 + "  ".join("top%d=%d" % (k, h2[k]) for k in TIERS))

    print("\n--- 诊断：t1 最大块概率 ---")
    print("  marginal  mean %.4f  max %.4f" % (sum(mb1) / len(mb1), max(mb1)))
    print("  level     mean %.4f  max %.4f" % (sum(mb2) / len(mb2), max(mb2)))

    print("\n--- 相对随机基准的 lift ---")
    for k in TIERS:
        base = (2 * k + 1) / 1e6
        print("  top%-6d marginal %6.3fx   level %6.3fx" %
              (k, h1[k] / (n1 * base), h2[k] / (n2 * base)))


if __name__ == "__main__":
    main()
