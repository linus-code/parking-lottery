# -*- coding: utf-8 -*-
"""Probe: verify alternative-number spread / union coverage rigorously.

estimate_marginals(days, prices) takes prices as an INDEXED LIST, not a dict
(fixed from the earlier KeyError: 0).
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
    marg = []
    for o in B.KEYS:
        marg.append(B.estimate_marginals(dsl, [prices[o][i] for i in sl]))
    p = B.build_grid_p([m["combo"] for m in marg])
    print("P size=%d sum=%.6f src=%s" % (len(p), sum(p), src))

    hdr = ("tier", "winW", "cur%", "new%", "disjMax%", "rnd8%", "curQ", "newQ")
    print("%-7s %-6s %-9s %-9s %-10s %-9s %-7s %-7s" % hdr)
    for rank_top in TIERS:
        k = B.rank_to_k(rank_top)
        h = B.window_half_width(k)
        win_w = 2 * h + 1
        off = B.build_offset_weights([m["combo"] for m in marg])
        rec = B.recommend(p, k, off)

        out_cur = B.alternatives(p, k, count=8, min_gap=B.ALT_MIN_GRID_GAP,
                                 exclude_grid=rec["grid"])
        cur = [rec["num"]] + [it["num"] for it in out_cur["items"]]

        new_gap = max(B.ALT_MIN_GRID_GAP, win_w)
        out_new = B.alternatives(p, k, count=8, min_gap=new_gap,
                                 exclude_grid=rec["grid"])
        new = [rec["num"]] + [it["num"] for it in out_new["items"]]

        u_cur = 100.0 * number_union_size(cur, k) / B.RING_SIZE
        u_new = 100.0 * number_union_size(new, k) / B.RING_SIZE
        dmax = 100.0 * min(8 * (2 * k + 1), B.RING_SIZE) / B.RING_SIZE
        rnd = 100.0 * 8 * (2 * k + 1) / B.RING_SIZE

        print("%-7d %-6d %-9.4f %-9.4f %-10.4f %-9.4f %-7.4f %-7.4f" % (
            rank_top, win_w, u_cur, u_new, dmax, rnd,
            out_cur["quality_ratio"], out_new["quality_ratio"]))
        print("        cur n=%d gap=%d numgap=%d lvl=%d nums=%s" % (
            len(cur) - 1, out_cur["actual_min_gap"], out_cur["num_min_gap"],
            out_cur["relax_level"], cur))
        print("        new n=%d gap=%d numgap=%d lvl=%d nums=%s" % (
            len(new) - 1, out_new["actual_min_gap"], out_new["num_min_gap"],
            out_new["relax_level"], new))


if __name__ == "__main__":
    main()
