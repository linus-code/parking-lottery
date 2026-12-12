# -*- coding: utf-8 -*-
"""Probe: for each tier, sweep required grid gap and report
(union coverage over 9 numbers, quality_ratio).

Goal: maximize dispersion SUBJECT TO quality_ratio >= QUALITY_FLOOR,
so the floor never has to be lowered.
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
import build_model as B

TIERS = (1000, 3000, 6000, 20000)


def number_union_size(nums, K):
    covered = np.zeros(B.RING_SIZE, dtype=bool)
    for num in nums:
        idx = (np.arange(num - K, num + K + 1)) % B.RING_SIZE
        covered[idx] = True
    return int(covered.sum())


def main():
    data, src = B.load_csv()
    days, prices = B.align_common(data)
    sl = list(range(len(days) - 476, len(days)))
    dsl = [days[i] for i in sl]
    marg = [B.estimate_marginals(dsl, [prices[o][i] for i in sl]) for o in B.KEYS]
    combo = [m["combo"] for m in marg]
    p = B.build_grid_p(combo)
    off = B.build_offset_weights(combo)

    print("QUALITY_FLOOR=%.2f\n" % B.QUALITY_FLOOR)
    for rank_top in TIERS:
        k = B.rank_to_k(rank_top)
        h = B.window_half_width(k)
        win_w = 2 * h + 1
        rec = B.recommend(p, k, off)
        print("tier %-6d window_width=%d  primary=%06d" % (rank_top, win_w, rec["num"]))
        best = None
        for gap in (1001, 1201, 1501, 2001, 2501, 3001, 3501, 4001, 5001, 6001):
            out = B.alternatives(p, k, count=8, min_gap=gap, exclude_grid=rec["grid"])
            nums = [rec["num"]] + [it["num"] for it in out["items"]]
            cov = 100.0 * number_union_size(nums, k) / B.RING_SIZE
            q = out["quality_ratio"]
            ok = "OK " if q >= B.QUALITY_FLOOR else "LOW"
            mark = ""
            if gap == win_w:
                mark = "  <= window width"
            if gap == 1001:
                mark += "  <= current"
            print("   gap=%-5d cov=%7.4f%%  q=%.4f %s  actual_grid_gap=%-5d num_gap=%-6d lvl=%d%s"
                  % (gap, cov, q, ok, out["actual_min_gap"], out["num_min_gap"],
                     out["relax_level"], mark))
            if q >= B.QUALITY_FLOOR and (best is None or cov > best[1]):
                best = (gap, cov, q)
        print("   -> best gap within floor: %s\n" % (best,))


if __name__ == "__main__":
    main()
