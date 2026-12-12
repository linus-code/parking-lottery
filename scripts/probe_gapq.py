# -*- coding: utf-8 -*-
"""Probe: quality_ratio vs gap for the CURRENT model, with safety margin."""
import os, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
import build_model as B

def union(nums, k):
    ivs = []
    for n in nums:
        lo, hi = (n - k) % B.RING_SIZE, (n + k) % B.RING_SIZE
        if lo <= hi: ivs.append((lo, hi))
        else: ivs.append((lo, B.RING_SIZE - 1)); ivs.append((0, hi))
    ivs.sort(); tot = 0; cl, ch = ivs[0]
    for lo, hi in ivs[1:]:
        if lo <= ch + 1:
            if hi > ch: ch = hi
        else:
            tot += ch - cl + 1; cl, ch = lo, hi
    return tot + ch - cl + 1

m = B.build_model.__doc__
data, src = B.load_csv()
days, prices = B.align_common(data)
sl = list(range(len(days) - 476, len(days)))
dsl = [days[i] for i in sl]
marg = [B.estimate_marginals(dsl, [prices[o][i] for i in sl]) for o in B.KEYS]
combo = [x["combo"] for x in marg]
p = B.build_grid_p(combo); off = B.build_offset_weights(combo)

print("QUALITY_FLOOR=%.2f  ALT_MIN_GRID_GAP=%d\n" % (B.QUALITY_FLOOR, B.ALT_MIN_GRID_GAP))
for rt in (1000, 3000, 6000, 20000):
    k = B.rank_to_k(rt); h = B.window_half_width(k); ww = 2*h+1
    rec = B.recommend(p, k, off)
    print("tier %-6d winW=%-5d gaps=%s" % (rt, ww, B.dispersion_gaps(k)))
    for g in B.dispersion_gaps(k):
        a = B.alternatives(p, k, count=8, min_gap=g, exclude_grid=rec["grid"])
        nums = [rec["num"]] + [i["num"] for i in a["items"]]
        cov = 100.0*union(nums, k)/B.RING_SIZE
        print("    gap=%-5d q=%.4f %s cov=%7.4f%% margin=%+.4f" % (
            g, a["quality_ratio"], "OK " if a["quality_ratio"] >= B.QUALITY_FLOOR else "LOW",
            cov, a["quality_ratio"] - B.QUALITY_FLOOR))
    print()
