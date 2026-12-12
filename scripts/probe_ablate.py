# -*- coding: utf-8 -*-
"""探针 6：消融实验 —— t2（海尔生物）/ t3（盈康生命）到底有没有贡献？

三股各自贡献一段：
  t1（海尔智家 two_digits）→ 决定 g 的高 3 位（1000 格 = 10000 号，占环 1.0%）
  t2（海尔生物 two_digits）→ 决定 g 的中 2 位（10 格 = 100 号）
  t3（盈康生命 two_digits）→ 角位决定格内偏移，分位决定 g 的低 1 位

消融：把某一股替换成「均匀分布」（等价于该股无信息），看命中数变化。
若替换后命中数不变，说明该股对当前档位无贡献，页面「三股协同」的说法就该改。
"""
import datetime as dt
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
import build_model as B

KEYS = B.KEYS
TIERS = (1000, 3000, 6000, 20000)
LAM = B.DECAY_LAMBDA
YEARS = 2.0


def win_idx(days, end_idx, years=YEARS):
    end = dt.date(*map(int, days[end_idx].split("-")))
    y = int(years)
    try:
        start = end.replace(year=end.year - y)
    except ValueError:
        start = end.replace(year=end.year - y, day=28)
    if years - y > 0:
        start = start - dt.timedelta(days=int(round(365 * (years - y))))
    return [i for i, d in enumerate(days[:end_idx + 1])
            if dt.date(*map(int, d.split("-"))) >= start]


def est100(sub, lam=LAM):
    n = float(len(sub))
    fen = np.bincount(sub // 10, minlength=10).astype(float)
    jiao = np.bincount(sub % 10, minlength=10).astype(float)
    fen = (fen + lam / 10.0) / (n + lam)
    jiao = (jiao + lam / 10.0) / (n + lam)
    return np.outer(fen, jiao).reshape(-1)


def est10(sub, lam=LAM):
    n = float(len(sub))
    cnt = np.bincount(sub, minlength=10).astype(float)
    return (cnt + lam / 10.0) / (n + lam)


UNIF100 = np.full(100, 0.01)
UNIF10 = np.full(10, 0.1)


def window_sums(P, h):
    n = P.size
    tri = np.concatenate([P, P, P])
    pre = np.concatenate([[0.0], np.cumsum(tri)])
    i = np.arange(n)
    return pre[i + n + h + 1] - pre[i + n - h]


def run(days, t1, t2, t3, drop=()):
    hits = {k: 0 for k in TIERS}
    nt = 0
    for t in range(260, len(days)):
        idxs = win_idx(days, t - 1)
        if len(idxs) < 60:
            continue
        p1 = UNIF100 if "t1" in drop else est100(t1[idxs])
        p2 = UNIF100 if "t2" in drop else est100(t2[idxs])
        g3 = UNIF10 if "t3" in drop else est10(t3[idxs] // 10)
        P = np.einsum("i,j,k->ijk", p1, p2, g3).reshape(-1)
        # offset：t3 角位（若 t3 被 drop 则均匀 → j 取 0）
        if "t3" in drop:
            j = 0
        else:
            jc = (np.bincount(t3[idxs] % 10, minlength=10).astype(float) + LAM / 10.0) \
                 / (len(idxs) + LAM)
            j = int(np.argmax(jc))
        x = t1[t] * 10000 + t2[t] * 100 + t3[t]
        for k in TIERS:
            W = window_sums(P, B.window_half_width(k))
            n = int(np.argmax(W))
            num = n * 10 + j
            d = abs(x - num)
            if min(d, B.RING_SIZE - d) <= k:
                hits[k] += 1
        nt += 1
    return hits, nt


def main():
    data, src = B.load_csv()
    days, prices = B.align_common(data)
    t1 = np.array([B.two_digits_cents(prices[KEYS[0]][i]) for i in range(len(days))])
    t2 = np.array([B.two_digits_cents(prices[KEYS[1]][i]) for i in range(len(days))])
    t3 = np.array([B.two_digits_cents(prices[KEYS[2]][i]) for i in range(len(days))])

    cases = [
        ("full（三股）", ()),
        ("drop t3（盈康生命）", ("t3",)),
        ("drop t2（海尔生物）", ("t2",)),
        ("drop t3+t2", ("t3", "t2")),
    ]
    print("%-22s %s" % ("case", "  ".join("top%-6d" % k for k in TIERS)))
    base = None
    for name, drop in cases:
        h, nt = run(days, t1, t2, t3, drop)
        if base is None:
            base = h
        cells = []
        for k in TIERS:
            cells.append("%2d(%.2fx)" % (h[k], h[k] / (nt * (2 * k + 1) / 1e6)))
        print("%-22s %s" % (name, "  ".join("%-10s" % c for c in cells)))
    print("\nn_test = %d" % nt)


if __name__ == "__main__":
    main()
