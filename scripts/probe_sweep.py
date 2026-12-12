# -*- coding: utf-8 -*-
"""探针 5（修正版）：在真实 walk-forward 命中数上扫描 p1 估计器。

修正了上一版的两处 bug
--------------------
1. 错误地把 p2（t2 的 100 类）reshape 成 (10,10) 再 sum(axis=1)，压缩成 10 维，
   导致网格只剩 1/10（10000 而不是 100000），top20000 一列完全算错。
2. 该 bug 同时破坏了 p1 与 q 的独立性假设（网格变小 => 窗口覆盖的块数变多）。

正确结构
------
g = t1*1000 + u,  u = t2*10 + (t3//10)  ∈ [0, 1000)
P(g) = p1[t1] * q(u),  q(u) = p2[t2] * g3[t3//10]
窗口宽 2h+1：top1000 201 / top3000 601 / top6000 1201 / top20000 4001 格
"""
import datetime as dt
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
import build_model as B

KEYS = B.KEYS
TIERS = (1000, 3000, 6000, 20000)


def win_idx(days, end_idx, years):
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


def est_100(sub, lam):
    """two_digits 的 100 类分布（fen x jiao 乘积 + 收缩）。"""
    n = float(len(sub))
    fen = np.bincount(sub // 10, minlength=10).astype(float)
    jiao = np.bincount(sub % 10, minlength=10).astype(float)
    fen = (fen + lam / 10.0) / (n + lam)
    jiao = (jiao + lam / 10.0) / (n + lam)
    return np.outer(fen, jiao).reshape(-1)


def p1_variants(sub, lam, mode):
    """p1 的 100 维分布。

    product  —— fen x jiao（现行）
    fen_only —— 只用 fen，块内 10 个 t1 等分（jiao 信息完全丢弃）
    own_jiao —— 只用生命股 t1 自己的 jiao（与现行相同，保留对照）
    """
    n = float(len(sub))
    fen = np.bincount(sub // 10, minlength=10).astype(float)
    fen = (fen + lam / 10.0) / (n + lam)
    if mode == "fen_only":
        return np.repeat(fen / 10.0, 10)
    jiao = np.bincount(sub % 10, minlength=10).astype(float)
    jiao = (jiao + lam / 10.0) / (n + lam)
    return np.outer(fen, jiao).reshape(-1)


def window_sums(P, h):
    n = P.size
    tri = np.concatenate([P, P, P])
    pre = np.concatenate([[0.0], np.cumsum(tri)])
    i = np.arange(n)
    return pre[i + n + h + 1] - pre[i + n - h]


def run(days, t1, t2, t3, years, lam, mode, start=260):
    hits = {k: 0 for k in TIERS}
    nt = 0
    off_lam = B.DECAY_LAMBDA
    for t in range(start, len(days)):
        idxs = win_idx(days, t - 1, years)
        if len(idxs) < 60:
            continue
        p1 = p1_variants(t1[idxs], lam, mode)          # 100
        p2 = est_100(t2[idxs], lam)                    # 100
        sub3 = t3[idxs]
        g3 = np.bincount(sub3 // 10, minlength=10).astype(float)
        g3 = (g3 + lam / 10.0) / (len(sub3) + lam)      # 10
        # 正确的 100000 格：g = t1*1000 + t2*10 + g3idx
        P = np.einsum("i,j,k->ijk", p1, p2, g3).reshape(-1)
        assert P.size == 100000, P.size
        jc = np.bincount(sub3 % 10, minlength=10).astype(float)
        jc = (jc + off_lam / 10.0) / (len(sub3) + off_lam)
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
    print("data %d days %s..%s" % (len(days), days[0], days[-1]))

    rows = []
    for years in (1.0, 1.5, 2.0, 3.0):
        for lam in (60.0, 120.0, 240.0):
            for mode in ("product", "fen_only"):
                h, nt = run(days, t1, t2, t3, years, lam, mode)
                rows.append((years, lam, mode, h, nt))
                print("  lb=%.1fy lam=%-5.0f %-9s " % (years, lam, mode) +
                      "  ".join("top%-5d %2d(%5.2fx)" % (k, h[k], h[k] / (nt * (2 * k + 1) / 1e6))
                                for k in TIERS))
    print("\n=== 各档最优 ===")
    for k in TIERS:
        best = max(r[3][k] for r in rows)
        top = [(r[0], r[1], r[2]) for r in rows if r[3][k] == best]
        print("  top%-6d max=%2d (%.2fx)  by %s"
              % (k, best, best / (rows[0][4] * (2 * k + 1) / 1e6), top[:3]))
    print("\n=== 四档合计命中（简单加总，作稳健性参考） ===")
    rows.sort(key=lambda r: -sum(r[3].values()))
    for r in rows[:6]:
        print("  lb=%.1f lam=%-4.0f %-9s total=%d  %s"
              % (r[0], r[1], r[2], sum(r[3].values()), {k: r[3][k] for k in TIERS}))


if __name__ == "__main__":
    main()
