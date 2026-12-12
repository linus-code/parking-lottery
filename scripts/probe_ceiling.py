# -*- coding: utf-8 -*-
"""探针 4：三个决定性问题。

Q1 现行 p1 的形状：信号到底是「fen1=0 家族整体抬高」还是「单个块特别高」？
   若 p1[max] 明显高于家族均值，说明 jiao1（给定 fen1=0 的条件）也有结构 → 可挖。
Q2 序列有无记忆：P(t1_t | t1_{t-1}) 能否赢过边缘分布（对数损失）？
Q3 天花板：若 p1 完全已知（全样本估计，作弊），top-k 命中率能到多少？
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


def win(days, end_idx, years=2.0):
    end = dt.date(*map(int, days[end_idx].split("-")))
    y = int(years)
    try:
        start = end.replace(year=end.year - y)
    except ValueError:
        start = end.replace(year=end.year - y, day=28)
    frac = years - y
    if frac > 0:
        start = start - dt.timedelta(days=int(round(365 * frac)))
    return [i for i, d in enumerate(days[:end_idx + 1])
            if dt.date(*map(int, d.split("-"))) >= start]


def two_d(idxs, pk):
    return np.array([B.two_digits_cents(pk[i]) for i in idxs], dtype=np.int64)


def prod_p1(t, lam=120.0):
    cnt = np.bincount(t, minlength=100).astype(float)
    n = float(len(t))
    fen = np.zeros(10); jiao = np.zeros(10)
    for v in t:
        fen[v // 10] += 1.0
        jiao[v % 10] += 1.0
    fen = (fen + lam / 10.0) / (n + lam)
    jiao = (jiao + lam / 10.0) / (n + lam)
    return np.outer(fen, jiao).reshape(-1), fen, jiao


def main():
    data, src = B.load_csv()
    days, prices = B.align_common(data)
    pk = prices[KEYS[0]]
    allt = two_d(range(len(days)), pk)
    print("data %d days %s..%s" % (len(days), days[0], days[-1]))

    # ---------- Q1：现行 p1 形状（最后一个交易日） ----------
    idxs = win(days, len(days) - 2)
    p1, fen, jiao = prod_p1(allt[idxs])
    order = np.argsort(-p1)
    fam = [t for t in range(100) if t // 10 == 0]
    print("\n=== Q1 现行 p1 形状（窗口 %d 天） ===" % len(idxs))
    print("P(fen1=0) 家族总概率 = %.4f（%d 个块，家族均值 %.4f）"
          % (p1[fam].sum(), len(fam), p1[fam].mean()))
    print("p1[max] = %.4f @ t1=%02d" % (p1[order[0]], order[0]))
    print("p1[max] / 家族均值 = %.3f" % (p1[order[0]] / p1[fam].mean()))
    print("p1[max] / 均匀(0.01) = %.3f" % (p1[order[0]] / 0.01))
    print("top15 块: " + ", ".join("%02d:%.4f" % (t, p1[t]) for t in order[:15]))
    print("fen 分布: " + ", ".join("%d:%.3f" % (i, fen[i]) for i in range(10)))
    print("jiao 分布: " + ", ".join("%d:%.3f" % (i, jiao[i]) for i in range(10)))

    # ---------- Q1b：切半稳定性 —— 前半段与后半段各自的高块是否重合 ----------
    half = len(idxs) // 2
    pa, _, _ = prod_p1(allt[idxs[:half]])
    pb, _, _ = prod_p1(allt[idxs[half:]])
    ta, tb = np.argsort(-pa)[:10], np.argsort(-pb)[:10]
    print("\n前半段 top10: " + " ".join("%02d" % t for t in ta))
    print("后半段 top10: " + " ".join("%02d" % t for t in tb))
    print("重合个数 = %d / 10" % len(set(ta.tolist()) & set(tb.tolist())))
    print("相关系数 corr(pa, pb) = %.4f" % float(np.corrcoef(pa, pb)[0, 1]))

    # ---------- Q2：序列记忆（对数损失） ----------
    print("\n=== Q2 序列记忆：P(t1_t | t1_{t-1}) vs 边缘 ===")
    ll_m = ll_c = 0.0
    n = 0
    for t in range(300, len(days)):
        idx = win(days, t - 1)
        if len(idx) < 120:
            continue
        base, _, _ = prod_p1(allt[idx])
        prev = allt[t - 1]
        # 一阶马尔可夫 + 收缩到边缘（w 为条件权重）
        W = 30.0
        cnt = np.zeros(100)
        for i in idx[:-1]:
            if allt[i] == prev:
                cnt[allt[i + 1]] += 1.0
        tot = cnt.sum()
        if tot >= 5:
            cond = (cnt + W * base) / (tot + W)
        else:
            cond = base
        a = allt[t]
        ll_m += -math.log(max(base[a], 1e-12))
        ll_c += -math.log(max(cond[a], 1e-12))
        n += 1
    print("样本 n=%d  边缘 logloss=%.4f  一阶马尔可夫=%.4f  差=%.4f"
          % (n, ll_m / n, ll_c / n, (ll_m - ll_c) / n))

    # ---------- Q3：天花板（p1 用全样本估计 = 作弊上界） ----------
    print("\n=== Q3 天花板：p1 用全样本（作弊），仅评估窗口选择 ===")
    p1_oracle, _, _ = prod_p1(allt)
    # 格空间：把 p1 放在 t1 块上，块内 u 用 t2/t3 的乘积形状（均匀无关，取平坦）
    # 简化：窗口宽 1201 格 => 覆盖 1 块 + 0.201 邻块；直接算 p1 上的「1.201 块滑动和」
    def block_win(p, frac):
        return np.array([p[i] + frac * max(p[(i - 1) % 100], p[(i + 1) % 100])
                         for i in range(100)])
    print("%-8s %6s %10s %10s %8s" % ("tier", "格宽", "块覆盖", "最优窗口", "lift"))
    for k in TIERS:
        grids = 2 * B.window_half_width(k) + 1
        frac = max(0.0, (grids - 1000) / 1000.0)
        if grids < 1000:
            # 窗口完全在块内：只能取块内最优 201 格，块内平坦 => p/10*grids
            frac = -1
        if frac < 0:
            best = p1_oracle.max() * grids / 1000.0
            # 也可以跨块边界取两块各一半 => 平均
            best = max(best, (p1_oracle.max() + p1_oracle.min()) * grids / 2000.0)
        else:
            best = block_win(p1_oracle, frac).max()
        base = (2 * k + 1) / 1e6
        print("%-8d %6d %10s %10.4f %8.2fx"
              % (k, grids, ("%.3f" % frac) if frac >= 0 else "块内", best, best / base))

    # 现行模型的实际 p1[max]
    print("\n现行窗口概率 p1[max]=%.4f -> top6000 理论 lift = %.2fx"
          % (p1.max(), p1.max() / ((2 * 6000 + 1) / 1e6)))


if __name__ == "__main__":
    main()
