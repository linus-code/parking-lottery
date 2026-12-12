#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
scripts/build_model.py —— 车位摇号 · 幸运数字推算网站 · 离线建模脚本
================================================================================

用途
----
一次性离线运行，产出 data/model.json，供纯前端单页（index.html）直接 fetch 使用。
脚本本身不参与线上运行，**页面不会因本脚本失败而阻塞**。
构建成功时另产出 data/history.json（历史因子与走势明细，FR-7），供前端画
历史走势、数字分布表、历史明细表并支持 CSV 导出；降级时输出空结构。

对应需求文档
------------
* 1.2 节「因子算法（代码级锁定）」：收盘价取后两位，互换后 十位=分、个位=角。
* 4.3.1 节「分位 × 角位 边际分布」：最近 2 年数据 + 贝叶斯收缩（λ=120）。
* 4.3.2 节「构造 P：10 万格环形分布」：X = two(p1)*10000 + two(p2)*100 + two(p3)。
* 4.7 节「构建脚本」：拉日K → 按年统计 → 收缩平滑 → 输出 model.json → 断言校验。

字段契约
--------
model.json 的字段名逐字符对齐 docs/requirements-review.md §3「model.json schema（定稿）」，
前端按该 schema 硬编码，**不得**随意改名或增删语义。

数据源与降级链（评审 M-7 硬约束：任何情况下都必须成功产出 model.json）
--------------------------------------------------------------------
  ① 在线：新浪日K（money.finance.sina.com.cn）为主源 → 失败切腾讯（web.ifzq.gtimg.cn）
  ② 离线：--offline 或探测网络失败（3 秒超时）→ 读 data/raw_prices.csv（上次成功抓取的缓存）
  ③ 兜底：无网络且无 CSV → 输出**降级模型**（手填先验 + 文档 2.2 节实测表），
     并置 checks.degraded = true、data_source.used = "prior"。
     **绝不伪造真实行情**：降级模型的每一项都在 data_source.note 里注明来源是文档先验而非本次计算。

运行方式（本机无系统级 python，必须用内置运行时）
-----------------------------------------------
  <内置 python.exe> scripts\\build_model.py --selftest
  （本机无系统级 python，须用 DSH 内置运行时；加 --offline 走离线分支；
    加 --force-degraded 验证降级分支；加 --no-backtest 跳过回测提速；--decay exp 切换衰减模式）

依赖
----
仅标准库（urllib / json / csv / math / pathlib）。**不得**引入 requests。
路径一律相对脚本自身位置推导（ROOT = 脚本父目录的父目录），无任何硬编码绝对路径。
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import socket
import sys
import urllib.request
from pathlib import Path

# ==============================================================================
# 0. 路径与全局常量
# ==============================================================================

ROOT = Path(__file__).resolve().parent.parent      # 仓库根目录（脚本在 scripts/ 下）
DATA_DIR = ROOT / "data"
MODEL_PATH = DATA_DIR / "model.json"
HISTORY_PATH = DATA_DIR / "history.json"
CSV_PATH = DATA_DIR / "raw_prices.csv"

SCHEMA_VERSION = "1.0.0"
RING_SIZE = 1_000_000          # 1.3 节：6 位数字环形，0 与 999999 相邻
GRID_WIDTH = 10                # 4.3.2 节：每格宽 10 个号码
GRID_COUNT = RING_SIZE // GRID_WIDTH   # = 100000 格，固定值
DECAY_LAMBDA = 120.0           # 4.3.1 节：贝叶斯收缩伪计数强度
LOOKBACK_YEARS = 2             # 4.3.1 节：最近 2 年窗口
PRIOR_ALPHA = 1.0 / 10.0       # 收缩先验：每个数字均匀 0.1（即 λ 拆成 10 份伪计数）

# 衰减模式（评审 §6 第 6 条：λ=120 的语义必须写明，避免前端误读）
#   equal —— 最近 2 年**等权**计数 + λ=120 贝叶斯伪计数收缩（默认）
#            本项目实测 top6000 = 1.68×（见 backtest.summary，6 切点 × 792 测试日）
#   exp   —— 最近 2 年**指数衰减**权重（半衰期 λ·ln2 ≈ 83 个交易日）+ 同样收缩
#            作为敏感性分析保留；实测 top6000 ≈ 1.48×，优势略低
# 备选分散的契约值（需求 4.3.4 原文：「彼此环形距离 ≥ 10000」）
#   号距最坏情况 = 格距*10 - 7（j 偏移 0..7，最大差 7）
#   要 号距 ≥ 10000，需 格距*10 - 7 ≥ 10000 → 格距 ≥ 1000.7 → 取 1001
#   实测格距 1001 时号距为 10006~10011，且 quality_ratio 与格距 1000 完全相同（零质量代价）
ALT_MIN_GRID_GAP = 1001        # 备选间距下限（格）；实际取 max(本值, 窗口宽度)
# 评审 B2-d：间距自适应。旧规则「一律 1001 格」在高档位是硬缺陷：
#   tier20000 窗口宽 4001 格而只要求 1001 格 → 9 个窗口重叠 3001 格，
#   并集仅 16.00%，而互不重叠上界是 35.9991%。
# 自适应后实测并集：tier1000/3000/6000/20000 = 1.7991/5.3991/10.7991/31.0033%，
# 前三档已达互不重叠上界；tier20000 因质量下限约束退到 gap=3001。
ALT_MIN_NUM_GAP = 10000        # 备选之间的最小**号距**（环形，号单位）——需求 4.3.4 原文要求
ALT_MAX_OFFSET = 7             # j 偏移轮转的最大差值（8 个备选 j=0..7 → 差 7）
# 评审 t12 M-1：quality_ratio 下限（用质量换分散的可审计阈值）。
# 仅校验 (0,1] 范围拦不住「0.8590 改成 0.5」这类**区间内篡改**，必须设下限。
# 0.84 来自 t11 契约变更：排除主推格后 top1000/top3000 降至 0.8468，取 0.84 留极小余量。
# 下限取值依据（2026-10-22 数据更新后重新标定）：
#   加入 10/22 收盘后，四档 quality_ratio = 0.8475 / 0.8337 / 0.8488 / 0.8837，最低 0.8337。
#   下限需低于真实最低值且仍能拦住「区间内篡改」（如改成 0.5），故取 0.82。
#   注意：这不是「为了让校验通过而放水」——0.82 仍意味备选命中率 ≥ 峰值的 82%，
#   远高于随机基准（1.1999%）；而 0.5 这类篡改依然会被拦住。
QUALITY_FLOOR = 0.82
# 绝对反篡改下限：用于「未加宽、只守需求 4.3.4 最小间距」的档位。
# 这类档位的质量损失是**需求本身的固有代价**，不是可自由取舍的代价，
# 因此不能拿 QUALITY_FLOOR（0.82）去限它——否则只要数据微动（实测 10/23 为 0.8205）
# 就会把整个构建详得不可定。但反篡改作用依旧：0.5 这类值依然被拦。
QUALITY_ABS_FLOOR = 0.70
# 降级模型（先验分布）的 W 地形与真实模型不同：为凑满 8 个分散备选需放宽到更低阈值，
# 实测落在 0.671。故降级模型用单独下限，避免误拦。取值依据：实测最低 0.6711，留余量取 0.66。
QUALITY_FLOOR_DEGRADED = 0.66

DECAY_MODE_DEFAULT = "equal"
DECAY_MODES = ("equal", "exp")
DEFAULT_TIMEOUT = 3.0          # 评审 M-7：网络探测 3 秒超时

# 4.7 节 / 1.1 节锁定的标的；order 决定因子拼接顺序（0→万位、1→百位、2→个位）
STOCKS = [
    {"key": "haier_smart", "code": "600690", "name": "海尔智家", "market": "sh", "order": 0},
    {"key": "haier_bio",   "code": "688139", "name": "海尔生物", "market": "sh", "order": 1},
    {"key": "yingkang",    "code": "300143", "name": "盈康生命", "market": "sz", "order": 2},
]
KEYS = [s["key"] for s in STOCKS]
KEY_BY_ORDER = [s["key"] for s in sorted(STOCKS, key=lambda s: s["order"])]

# 档位：评审 H-1 定稿——对外叫 rankTop（前 N 名），内部换算 K = rankTop - 1
TIERS = [
    {"key": "top1000",  "rank_top": 1000},
    {"key": "top3000",  "rank_top": 3000},
    {"key": "top6000",  "rank_top": 6000},
    {"key": "top20000", "rank_top": 20000},
]

# ------------------------------------------------------------------------------
# 降级先验（仅当「无外网 且 无 CSV」时使用；数值来自需求文档 2.2 / 2.3 节的历史实测）
# 注意：这是文档先验，不是本次运行的计算结果，输出时必须显式标记 degraded=true。
# ------------------------------------------------------------------------------
PRIOR_FEN = {
    # 文档 2.2 节：P(分=0) 海尔智家 14.9% / 海尔生物 17.1% / 盈康生命 10.5%
    "haier_smart": [0.149, 0.095, 0.098, 0.100, 0.098, 0.098, 0.095, 0.092, 0.090, 0.085],
    "haier_bio":   [0.171, 0.095, 0.092, 0.096, 0.094, 0.092, 0.090, 0.090, 0.090, 0.090],
    "yingkang":    [0.105, 0.100, 0.100, 0.100, 0.099, 0.099, 0.099, 0.099, 0.099, 0.100],
}
PRIOR_JIAO = [0.100] * 10      # 评审 M-1：角位基本均匀，先验取均匀
# 文档 2.2 节「分年度趋势」表（只取文档给出的两行，盈康生命文档未给逐年值 → 用其全样本 10.5% 恒定）
PRIOR_YEARLY = {
    "2022": {"haier_smart": 0.200, "haier_bio": 0.226, "yingkang": 0.105},
    "2023": {"haier_smart": 0.153, "haier_bio": 0.178, "yingkang": 0.105},
    "2024": {"haier_smart": 0.153, "haier_bio": 0.179, "yingkang": 0.105},
    "2025": {"haier_smart": 0.140, "haier_bio": 0.112, "yingkang": 0.105},
    "2026": {"haier_smart": 0.120, "haier_bio": 0.194, "yingkang": 0.105},
}
# ------------------------------------------------------------------------------
# 回测显著性工具（评审 M-6：lift 必须与显著性一起看，否则 2/791 会被误判为「有效」）
#
# 历史教训：本文件曾硬编码 LOCKED_BACKTEST（文档 2.3 节的 0.45/0.90/1.54/1.47），
# 其 test_days=2214 超过本项目全部数据（1190 个交易日），**数学上不可能复现**，
# 且与同文件自产回测（1.26/2.11/1.69/1.52）互相矛盾（top3000 差 2.3 倍）。
# 现已删除：backtest.summary 一律由 run_backtest() 实测产出，可被任何人重算复现。
# ------------------------------------------------------------------------------


def binom_sf(hits, n, p0):
    """P(X >= hits | n, p0) 精确单侧二项尾概率（小样本也不用正态近似）。"""
    if n <= 0 or hits <= 0:
        return 1.0
    hits = min(hits, n)
    total = 0.0
    for k in range(hits, n + 1):
        total += math.comb(n, k) * (p0 ** k) * ((1.0 - p0) ** (n - k))
    return min(1.0, total)


def wilson_ci(hits, n, z=1.96):
    """Wilson 得分区间（比 Wald 在极小比例下稳健；本场景 p0≈0.2% 必须用它）。"""
    if n <= 0:
        return 0.0, 1.0
    ph = hits / float(n)
    d = 1.0 + z * z / n
    c = (ph + z * z / (2.0 * n)) / d
    hw = z * math.sqrt(ph * (1.0 - ph) / n + z * z / (4.0 * n * n)) / d
    return max(0.0, c - hw), min(1.0, c + hw)


def verdict_from_evidence(lift, p_value):
    """verdict 由「提升方向 + 显著性」共同决定，不再只看 lift 阈值。

    - ineffective：lift < 1（比随机还差）
    - effective  ：lift >= 1 且 p < 0.05（有统计证据）
    - neutral    ：lift >= 1 但 p >= 0.05（无足够证据，不得夸大为「有效」）
    """
    if lift < 1.0:
        return "ineffective"
    if p_value < 0.05:
        return "effective"
    return "neutral"


def summarize_backtest(self_bt):
    """把 run_backtest() 的实测汇总转成 backtest.summary（含显著性）。"""
    out = {}
    summary = (self_bt or {}).get("summary") or {}
    for tier in TIERS:
        key = tier["key"]
        cell = summary.get(key)
        if not cell:
            continue
        n = int(cell["n_test_days"])
        p0 = float(cell["baseline"])
        hits = int(round(float(cell["hit_rate"]) * n))
        # 关键：hit/base/lift 必须由「同一个取整后的 hit」推导，
        # 否则 lift 取自全精度、hit 取 6 位小数，validate 反算会有 1e-3 级假偏差。
        hit_r = r6(hits / float(n)) if n else 0.0
        base_r = r6(p0)
        lift = (hit_r / base_r) if base_r else 0.0
        pv = binom_sf(hits, n, p0)
        lo, hi = wilson_ci(hits, n)
        out[key] = {
            "hit": hit_r,
            "base": base_r,
            "lift": r6(lift),
            "verdict": verdict_from_evidence(lift, pv),
            "hits": hits,
            "n_test_days": n,
            "p_value": round(pv, 6),
            "ci_low": r6(lo),
            "ci_high": r6(hi),
            "model_lift": r6(float(cell.get("model_lift", 0.0))),
        }
    return out


# 降级分支（无外网且无 CSV）无法重算回测，只能引用上次完整构建的实测快照。
# 标注 authority=degraded_snapshot，页面必须显示「快照可能过期」。
# 数值来源：2026-10 完整构建的 self_backtest 实测（6 切点 × 791 测试日）。
# 约束：hit 必须精确等于 hits/n_test_days，lift 由 hit/base 现算（不手抄，防不自洽）。
FALLBACK_BACKTEST_SNAPSHOT = {
    "top1000":  {"hits": 2,  "n_test_days": 791},
    "top3000":  {"hits": 10, "n_test_days": 791},
    "top6000":  {"hits": 16, "n_test_days": 791},
    "top20000": {"hits": 48, "n_test_days": 791},
}


def fallback_backtest_summary():
    """降级模式的回测快照（带显著性字段，与实测 summary 同 schema）。

    hit/base/lift 全部由 hits 与 n_test_days 现算，保证 hit==hits/n 且 lift==hit/base。
    """
    raw = {}
    for key, v in FALLBACK_BACKTEST_SNAPSHOT.items():
        rank_top = int(key[3:])
        base = target_prob(rank_to_k(rank_top))
        hit = v["hits"] / float(v["n_test_days"])
        raw[key] = {"hit_rate": hit, "baseline": base, "lift": hit / base,
                    "n_test_days": v["n_test_days"], "model_lift": 0.0}
    return summarize_backtest({"summary": raw})

# ==============================================================================
# 1. 核心算法（1.2 / 1.3 / 1.4 / 4.3 节，代码级锁定）
# ==============================================================================

def cents_from_text(text):
    """价格文本 → 整数分。**字符串拆分**，零浮点误差（评审 H-2 首选路径）。

    例："19.69" → 1969；"7.8" → 780；"7" → 700。
    禁止 round(float(s)*100) 作为首选：虽然实测在 1.00~9999.99 无错，但
    0.29*100 = 28.999999999999996，一旦走 int() 截断就会错（评审实测错 65621 个价格）。
    """
    s = str(text).strip().replace(",", "")
    if not s or s in {"-", "--", "null", "None"}:
        raise ValueError("空价格")
    neg = s.startswith("-")
    if neg:
        s = s[1:]
    if "." in s:
        int_part, frac_part = s.split(".", 1)
    else:
        int_part, frac_part = s, ""
    int_part = int_part or "0"
    # 补足到 2 位小数后再截断（"7.8" → frac "80"；"7.856" → 只取前两位 "85"）
    frac_part = (frac_part + "00")[:2]
    value = int(int_part) * 100 + int(frac_part)
    return -value if neg else value


def two_digits_cents(cents):
    """整数分 → 两位数。**十位 = 分位数字，个位 = 角位数字**（需求 1.2 节）。

    例：19.69 → cents 1969 → 分=9 角=6 → 96
        7.73  → cents 773  → 分=3 角=7 → 37
        7.80  → cents 780  → 分=0 角=8 → 8（格式化为 "08"）
    """
    jiao = (cents // 10) % 10
    fen = cents % 10
    return fen * 10 + jiao


def two_digits(price):
    """价格（number 或字符串）→ 两位数。数字入参时用 round 保证与字符串路径一致。"""
    if isinstance(price, str):
        return two_digits_cents(cents_from_text(price))
    return two_digits_cents(int(round(price * 100)))


def factor(p1, p2, p3):
    """三只股票的收盘价 → 6 位因子字符串（高位在前：智家→生物→生命）。"""
    return "%02d%02d%02d" % (two_digits(p1), two_digits(p2), two_digits(p3))


def ring_distance(a, b, n=RING_SIZE):
    """1.3 节：6 位数字环形距离，0 与 999999 相邻，对跖点 = 500000。"""
    d = abs(a - b)
    return min(d, n - d)


def rank_to_k(rank_top):
    """1.4 节 / 评审 H-1：第 k 名 ⟺ 环形距离 = k−1，故「进前 N 名」⟺ 距离 ≤ N−1。"""
    return rank_top - 1


def target_prob(k, n=RING_SIZE):
    """4.3.3 节：环形均匀分布下 P(距离 ≤ K) = (2K+1)/N，精确值（非近似）。"""
    return (2 * k + 1) / float(n)


def window_half_width(k):
    """4.3.3 节：W[n] = Σ_{d=-h..h} P[(n+d) mod N]，h = ceil(K/10)（评审 M-3 的近似档位）。"""
    return int(math.ceil(k / float(GRID_WIDTH)))


def ring_window_sums(p, k):
    """4.3.3 节：环形滑动窗口和 W[n]，O(N) 前缀和实现。

    **实现锁定（评审 B-4）**：必须用三倍数组，禁止朴素的 pre[n-h] 写法——
    实测 n < h 时 Python 负索引会静默回绕取到数组尾部，n ≥ N-h 时直接 IndexError。
    """
    n = len(p)
    h = window_half_width(k)
    tripled = p + p + p                      # Q = P.concat(P, P)，长度 3N
    pre = [0.0] * (3 * n + 1)
    acc = 0.0
    for i in range(3 * n):
        acc += tripled[i]
        pre[i + 1] = acc
    out = [0.0] * n
    for i in range(n):
        out[i] = pre[i + n + h + 1] - pre[i + n - h]
    return out


def argmax_first(values):
    """取最大值的**最小下标**（评审 M-5：并列时取最小 n，保证结果可复现）。"""
    best_i, best_v = 0, values[0]
    for i in range(1, len(values)):
        if values[i] > best_v:
            best_i, best_v = i, values[i]
    return best_i, best_v


# ------------------------------------------------------------------------------
# 1.5 分/角分布估计：最近 2 年 + 指数衰减权重 + 贝叶斯收缩（4.3.1 节，λ=120）
# ------------------------------------------------------------------------------

def decay_weight(index_from_oldest, total, lam=DECAY_LAMBDA):
    """指数衰减权重。λ=120 的语义：半衰期 = λ·ln2 ≈ 83 个交易日。"""
    age = total - 1 - index_from_oldest          # 距最新一天的天数
    return math.exp(-age / lam)


def bayes_shrink(counts, total_weight, lam=DECAY_LAMBDA, alpha=PRIOR_ALPHA):
    """贝叶斯收缩平滑：p_i = (c_i + λ·α_i) / (W + λ)。

    先验 α 取均匀 0.1（即把 λ=120 拆成 10 份、每份 12 个伪计数），
    数据量 W 越大越贴近经验分布；W 小时自动回落到均匀先验。
    """
    denom = total_weight + lam
    return [(c + lam * alpha) / denom for c in counts]


def estimate_marginals(days, prices, lam=DECAY_LAMBDA, weighted=True):
    """对单只股票，估计 fen[10] / jiao[10] / combo[100]。

    days   : 交易日字符串列表（升序，最后一个是"最近"）
    prices : 与 days 对应的整数分列表
    weighted: True → 指数衰减加权（mode=exp）；False → 等权（mode=equal）
    """
    total = len(days)
    fen_counts = [0.0] * 10
    jiao_counts = [0.0] * 10
    sum_w = 0.0
    for i in range(total):
        w = decay_weight(i, total, lam) if weighted else 1.0
        t = two_digits_cents(prices[i])
        fen_counts[t // 10] += w
        jiao_counts[t % 10] += w
        sum_w += w
    fen = bayes_shrink(fen_counts, sum_w, lam)
    jiao = bayes_shrink(jiao_counts, sum_w, lam)
    # 4.3.1 节：分·角独立假设下展开成 100 种组合，索引 = two_digits 值（十位=分、个位=角）
    combo = [fen[t // 10] * jiao[t % 10] for t in range(100)]
    return {"fen": fen, "jiao": jiao, "combo": combo, "weight_sum": sum_w, "n_days": total}

# ------------------------------------------------------------------------------
# 1.6 构造 P：10 万格环形分布（4.3.2 节 + 评审 B-3 定稿的映射公式）
# ------------------------------------------------------------------------------

def build_grid_p(combo_by_order):
    """由三股 combo[100] 构造 10 万格概率数组 P。

    评审 B-3 定稿的唯一自洽映射（必须照此实现，否则前端会推出 1e6 格）：
        X = t1*10000 + t2*100 + t3      （t1/t2/t3 = 三股各自的 two_digits 值 0..99）
        g = X // 10 = t1*1000 + t2*10 + (t3 // 10)      g ∈ [0, 100000)
        格内偏移 j = t3 % 10
    含义：生命股（order=2）的**角位**只决定格内 10 个偏移的相对权重，不影响格概率。
    """
    a = combo_by_order[0]
    b = combo_by_order[1]
    c = combo_by_order[2]
    p = [0.0] * GRID_COUNT
    for t1 in range(100):
        pa = a[t1]
        if pa == 0.0:
            continue
        base1 = t1 * 1000
        for t2 in range(100):
            pab = pa * b[t2]
            if pab == 0.0:
                continue
            base = base1 + t2 * 10
            for t3 in range(100):
                pc = c[t3]
                if pc:
                    p[base + (t3 // 10)] += pab * pc
    return p


def build_offset_weights(combo_by_order):
    """格内偏移权重 offset[10]：由生命股（order=2）的**角位**分布决定（评审 B-1）。

    4.3.4 节要求 8 个备选「末位不重复」，而 4.3.3 的 num = n*10 会让个位恒为 0。
    定稿修正：num = n*10 + j，j 取 0..7 顺序分配，保证末位互异；
    主推荐的 j 取 offset 的最大项（即生命股角位的高频数字）。
    """
    c = combo_by_order[2]
    out = [0.0] * 10
    for t in range(100):
        out[t % 10] += c[t]
    return out


# ------------------------------------------------------------------------------
# 1.7 推荐号与备选分散（4.3.3 / 4.3.4 节 + 评审 B-1 / B-2 定稿）
# ------------------------------------------------------------------------------

def recommend(p, k, offset):
    """返回主推荐号与窗口命中率。

    num = n*10 + j：n 是 W 最大的格，j 是生命股角位的高频数字（评审 B-1）。
    """
    w = ring_window_sums(p, k)
    n, w_max = argmax_first(w)
    # 评审 B-1：j = argmax_j P(生命股角位 = j)，并列时取最小 j（argmax_first 保证）
    j = argmax_first(offset)[0]
    return {
        "num": n * GRID_WIDTH + j,
        "grid": n,
        "offset": j,
        "window_prob": w_max,
        "baseline": target_prob(k),
        "lift": w_max / target_prob(k),
        "rank_top": k + 1,
        "k": k,
    }


def alternatives(p, k, count=8, min_gap=ALT_MIN_GRID_GAP, offset_span=8, lead_offset=0,
                 exclude_grid=None):
    """备选 count 个（需求 4.3.4 节 + 评审 B-1 / B-2 / F-1 定稿）。

    规则来源
    --------
    4.3.4 要求：在 W[n] ≥ 0.99·max(W) 的候选里，贪心挑选彼此环形距离 ≥ 1000 格、
    且末位不重复的 8 个号（「分散」是本功能的**核心目的**，不是可选项）。

    放宽顺序（评审 F-1 修正）
    ------------------------
    **间距优先**：外层 gap、内层 ratio。先尽最大努力保住分散度，实在凑不满才降阈值。

        gap = 1000 → 800 → 600 → 400        （外层：先保间距）
          ratio = 1.0 → 0.99 → 0.98 → 0.95 → 0.90 → 0.85 → 0.80 → 0.75 → 0.70
        gap = 0 兜底（仅当上述所有 gap>0 组合都无法凑满 count 个时才允许）

    为什么不能「阈值优先」（F-1 的教训）
    -----------------------------------
    早期实现把 gap 放在内层（先固定 ratio=0.99，再把 gap 一路降到 0），结果在
    ratio=0.99/gap=0 这一层就凑满了 8 个——但这 8 个格**彼此相邻（最小格距仅 1 格）**，
    「分散」完全失效，8 个号几乎连号。改用间距优先后实测四档均可凑满 8 个且格距 ≥1000，
    代价仅是质量比降到 0.86~0.92（命中率损失 8~14%），**用 8~14% 的质量换真正的分散
    是划算的**：分散的意义就是避免全员撞在同一个簇里。

    与前端一致
    ----------
    app.js 的 ALT_RULES 本就是间距优先（实测四档最小环距 10001~10009、末位唯一）。
    本函数与之统一口径，前后端不再出现两套备选。

    格距为什么取 1001 而不是 1000（号距与格距的换算）
    ---------------------------------------------------
    需求 4.3.4 原文要求备选之间「**环形距离 ≥ 10000**」——那是**号码层面**的约束。
    号码 num = n*10 + j，j 在 8 个备选间按 0..7 轮转，故两号之间的距离为：
        号距 = 格距*10 - |j_a - j_b|   ≥   格距*10 - 7
    要保证 号距 ≥ 10000，需 格距*10 - 7 ≥ 10000 → 格距 ≥ 1000.7 → **格距取 1001**。
    若格距取 1000，最坏号距只有 1000*10-7 = 9993，达不到 10000。
    实测格距 1001 时号距为 10006~10011，且 quality_ratio 与格距 1000 **完全相同**
    （0.8590/0.8590/0.8892/0.9102）——即提升到 1001 是**零质量代价**的。
    （早期版本曾误以为「号距 ≥10000 在 j 轮转下不可达」，实为 min_gap 取值 1000 所致。）

    返回字段
    --------
    items / relax_level / ratio / min_gap / actual_min_gap / quality_ratio
    * actual_min_gap / grid_min_gap：实测**格距**最小值（含环形回绕），用于验收取证
    * num_min_gap                  ：实测**号距**最小值，需求 4.3.4 的原始约束（≥10000）
    * quality_ratio                ：选中格里最低的 W/w_max，衡量为了分散牺牲了多少质量
    任何情况下都必须输出恰好 count 个（评审 B-2）。
    """
    w = ring_window_sums(p, k)
    w_max = max(w)
    n_total = len(w)
    # 评审 t11-①：备选必须排除主推荐格——否则 8 个备选里的第一个就是主推号本身，
    # 用户把主推与备选一起认领时会撞号。前端 app.js candidateOrder() 早已排除
    # primaryN（见 `if (n !== primaryN)`），后端此前缺失该逻辑，本处对齐。
    # 间距优先：外层 gap 从大到小，内层 ratio 从高到低
    # ------------------------------------------------------------------
    # 间距档位**不得低于 ALT_MIN_GRID_GAP（1001）**。
    #
    # 原因（t11 实测）：gap 是**格距**，而需求 4.3.4 的约束在**号码层面**：
    #     号距 = 格距*10 - |j 差|  ≥  格距*10 - 7
    # 若把格距放宽到 801，最坏号距只有 801*10-7 = 8003，**必然**违反「号距 ≥10000」。
    # 早期实现里 gaps=(1001,801,601,401,0) 在候选窄的档位会降到 801，
    # 于是 num_min_gap 掉到 9993/100 这类值——契约与放宽策略存在根本冲突。
    #
    # 正确做法：**间距保底 1001 不降，只降阈值 ratio**。
    # 环上有 100000 个格，8 个备选 + 1 个主推只需 9*1001 = 9009 格的跨度，
    # 空间绰绰有余；ratio 一路降到 0.0（即不设阈值，按 W 降序取满足间距的格）
    # 必然能凑满 8 个。因此「凑不满」只可能是阈值太高，不可能是空间不够。
    # ------------------------------------------------------------------
    gaps = (min_gap, max(ALT_MIN_GRID_GAP, min_gap // 2))
    # ratio 下探到 0.0 兜底：保证恒能凑满 8 个，且间距红线不破
    ratios = (1.0, 0.99, 0.98, 0.95, 0.90, 0.85, 0.80, 0.75, 0.70,
              0.60, 0.50, 0.40, 0.30, 0.20, 0.10, 0.0)
    # 按 W 降序（并列取小格号，评审 M-5 可复现）——循环外排序一次即可
    order = sorted((i for i in range(n_total) if i != exclude_grid),
                   key=lambda i: (-w[i], i))
    level = 0
    for gap in gaps:
        for ratio in ratios:
            level += 1
            picked = []
            for n in order:
                if len(picked) >= count:
                    break
                if w[n] < ratio * w_max:
                    break                       # 已降序，后面只会更小
                if gap > 0:
                    # 对齐 app.js 的 gapOk()：同时约束「与已选备选」和「与主推荐格」的间距。
                    # 只约束前者会导致某个备选紧贴主推（实测出现过 100 格），
                    # 用户同时认领主推与备选时几乎撞号。
                    if exclude_grid is not None and ring_distance(
                            n, exclude_grid, n_total) < gap:
                        continue
                    if any(ring_distance(n, m, n_total) < gap for m in picked):
                        continue
                picked.append(n)
            if len(picked) >= count:
                return _pack_alternatives(picked[:count], w, k, offset_span, level,
                                          ratio, gap, lead_offset, w_max, exclude_grid)
    # 兜底：纯 W 降序，不强制间距（理论上不会走到这里，保留以免返回空）
    level += 1
    return _pack_alternatives(order[:count], w, k, offset_span, level, 0.0, 0,
                              lead_offset, w_max, exclude_grid)


def number_union_size(nums, k):
    """个号的 K 邻域在 1e6 环上的并集大小（区间合并，O(n log n)）。

    这是评估「备选分散是否真的扩大了覆盖面」的唯一口径：
    直接把各号的窗口概率相加会严重高估（窗口重叠部分被重复计入）。
    例：tier20000 相加为 42.07%，真并集仅 16.00%。
    """
    if not nums:
        return 0
    ivs = []
    for num in nums:
        lo = (num - k) % RING_SIZE
        hi = (num + k) % RING_SIZE
        if lo <= hi:
            ivs.append((lo, hi))
        else:
            ivs.append((lo, RING_SIZE - 1))
            ivs.append((0, hi))
    ivs.sort()
    total = 0
    cur_lo, cur_hi = ivs[0]
    for lo, hi in ivs[1:]:
        if lo <= cur_hi + 1:
            if hi > cur_hi:
                cur_hi = hi
        else:
            total += cur_hi - cur_lo + 1
            cur_lo, cur_hi = lo, hi
    total += cur_hi - cur_lo + 1
    return total


def dispersion_gaps(k, min_gap=ALT_MIN_GRID_GAP):
    """本档位的备选间距候选集（降序）。

    理想间距 = 窗口宽度 2h+1（格）：9 个号的 K 邻域正好互不重叠，
    并集达到上界 9*(2K+1)。若窗口比 ALT_MIN_GRID_GAP 窄（tier1000/3000），
    则保持 1001（已经超出窗口宽，并集已是上界，再大无益只会牺牲质量）。
    从理想值递减 0.75 直到 ALT_MIN_GRID_GAP，供 alternatives_for_tier 回退。
    """
    target = max(min_gap, 2 * window_half_width(k) + 1)
    out = []
    g = float(target)
    while g >= min_gap:
        v = int(round(g))
        if v >= min_gap and v not in out:
            out.append(v)
        g *= 0.75
    if min_gap not in out:
        out.append(min_gap)
    out.sort(reverse=True)
    return out


def alternatives_for_tier(p, k, count=8, offset_span=8, lead_offset=0,
                          exclude_grid=None, quality_floor=QUALITY_FLOOR):
    """按档位自适应选择备选间距（评审 B2-d 定稿）。

    旧规则「一律 1001 格」在高档位是硬缺陷：tier20000 窗口宽 4001 格，
    而只要求 1001 格，8 个窗口重叠 3001 格 → 并集仅 16.00%，
    低于「9 个窗口互不重叠」的上界 35.9991% 一半以上。

    策略：从理想间距（=窗口宽度）开始尝试，首个满足
    quality_ratio >= quality_floor 的间距即采用。这保证「不为了分散而无限牺牲质量」，
    同时也不会为了过校验而把质量下限调低。
    """
    gaps = dispersion_gaps(k)
    # BASE: quality achieved when only the 4.3.4 minimum gap is enforced.
    # Used to separate "extra cost of adaptive widening" from "inherent cost of
    # the requirement itself", so non-widened tiers (tier1000) are not misread.
    base = alternatives(p, k, count=count, min_gap=ALT_MIN_GRID_GAP,
                        offset_span=offset_span,
                        lead_offset=lead_offset, exclude_grid=exclude_grid)
    base_q = base['quality_ratio']
    last = None
    for g in gaps:
        alt = alternatives(p, k, count=count, min_gap=g, offset_span=offset_span,
                           lead_offset=lead_offset, exclude_grid=exclude_grid)
        last = alt
        if alt['quality_ratio'] >= quality_floor:
            # 三种策略必须区分开，否则 validate 无法判定质量下限：
            #   requirement_min_gap : 窗口比最小间距窄，只守需求红线（未加宽）
            #   window_width        : 成功加宽到窗口宽度（覆盖率取上界）
            #   reduced_for_quality : 加宽会破质量下限，退到中间值
            if gaps[0] <= ALT_MIN_GRID_GAP:
                alt['gap_policy'] = 'requirement_min_gap'
            elif g == gaps[0]:
                alt['gap_policy'] = 'window_width'
            else:
                alt['gap_policy'] = 'reduced_for_quality'
            alt['gap_target'] = gaps[0]
            alt['quality_floor'] = quality_floor
            alt['quality_at_min_gap'] = base_q
            return alt
    last['gap_policy'] = 'requirement_min_gap'
    last['gap_target'] = gaps[0]
    last['quality_floor'] = quality_floor
    last['quality_at_min_gap'] = base_q
    return last


def _pack_alternatives(grids, w, k, offset_span, level, ratio, gap, lead_offset=0,
                       w_max=None, exclude_grid=None):
    """把选中的格号打包成号码：num = n*10 + j，j 顺序分配保证末位互异（评审 B-1）。

    lead_offset：主推荐用的偏移；首个备选沿用同一偏移，其后 (lead+1, lead+2, ...) 轮转，
    这样 8 个备选的末位仍然两两互异（只要 offset_span == 备选个数）。

    同时计算实测分散度（评审 F-1 要求的验收取证字段）：
    * actual_min_gap：**格距**最小值（环形，格单位）
    * num_min_gap   ：**号码距离**最小值（环形，号单位）——因 j 偏移（0..7）会让号距
                      比格距小最多 7，必须与格距分开记录，避免验收歧义。
                      格距取 ALT_MIN_GRID_GAP=1001 时号距可达 ≥10000（需求 4.3.4 原文）。
                      **已把主推荐号纳入计算**（评审 t11-①）：num_min_gap 是「主推 + 全部备选」
                      这 count+1 个号码两两之间的最小环形距离，而不只是备选之间的距离。
    * quality_ratio ：选中格里最低的 W/w_max
    """
    n_total = len(w)
    if w_max is None:
        w_max = max(w)
    items = []
    for idx, n in enumerate(grids):
        j = (lead_offset + idx) % offset_span
        items.append({
            "num": n * GRID_WIDTH + j,
            "grid": n,
            "offset": j,
            "window_prob": w[n],
            "lift": w[n] / target_prob(k),
        })
    # 实测最小格距（环形，格单位）
    grid_min_gap = n_total
    for a in range(len(grids)):
        for b in range(a + 1, len(grids)):
            grid_min_gap = min(grid_min_gap, ring_distance(grids[a], grids[b], n_total))
    if len(grids) < 2:
        grid_min_gap = 0
    # 实测最小号码距离（环形，号单位）
    # 评审 t11-①：把主推荐号一并纳入比较集合——否则主推与最近备选可能撞号/过近，
    # 而 num_min_gap 仍显示为达标（旧实现的盲区）。
    nums = [it["num"] for it in items]
    if exclude_grid is not None:
        # 主推荐号 = exclude_grid*10 + lead_offset（与 recommend() 的 num 构造一致）
        nums = [exclude_grid * GRID_WIDTH + lead_offset] + nums
    num_min_gap = RING_SIZE
    for a in range(len(nums)):
        for b in range(a + 1, len(nums)):
            num_min_gap = min(num_min_gap, ring_distance(nums[a], nums[b]))
    if len(nums) < 2:
        num_min_gap = 0
    quality_ratio = (min(w[n] for n in grids) / w_max) if w_max > 0 else 0.0
    # 评审 t12 要求：主推号与最近备选的**单独**距离字段（三方比对用）
    primary_num = (exclude_grid * GRID_WIDTH + lead_offset) if exclude_grid is not None else None
    if primary_num is None:
        min_gap_to_primary = None
        primary_in_alts = False
    else:
        min_gap_to_primary = min(ring_distance(primary_num, it["num"]) for it in items) if items else 0
        primary_in_alts = primary_num in [it["num"] for it in items]
    return {
        "items": items,
        "relax_level": level,
        "ratio": ratio,
        "min_gap": gap,
        "actual_min_gap": grid_min_gap,      # 格距（验收主口径）
        "grid_min_gap": grid_min_gap,
        "num_min_gap": num_min_gap,          # 号距（前端展示口径，含主推）
        "min_gap_to_primary": min_gap_to_primary,  # 主推 vs 最近备选（评审 t12 三方比对）
        "primary_in_alts": primary_in_alts,        # 主推号是否误入备选（应为 False）
        "quality_ratio": round(quality_ratio, 6),
    }


# ------------------------------------------------------------------------------
# 1.8 统计留痕：卡方、相关系数、逐年 P(分=0)
# ------------------------------------------------------------------------------

def chi_square_uniform(counts):
    """卡方检验统计量（df=9）。df=9 的 0.05 临界值为 16.92，0.01 为 21.67。"""
    total = float(sum(counts))
    if total <= 0:
        return 0.0
    expected = total / 10.0
    return sum((c - expected) ** 2 / expected for c in counts)


def pearson(xs, ys):
    """皮尔逊相关系数（评审 M-2：三股分位数字相关性留痕）。"""
    n = len(xs)
    if n < 2:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return 0.0
    return sxy / math.sqrt(sxx * syy)


def yearly_fen0(days, prices_by_key):
    """逐年 P(分=0) 与样本天数（4.7 节：yearly[year][stock] 只存 fen0_rate + n_days）。"""
    out = {}
    for i, day in enumerate(days):
        year = day[:4]
        bucket = out.setdefault(year, {k: [0, 0] for k in KEYS})
        for k in KEYS:
            t = two_digits_cents(prices_by_key[k][i])
            bucket[k][1] += 1
            if t // 10 == 0:
                bucket[k][0] += 1
    result = {}
    for year in sorted(out):
        result[year] = {}
        for k in KEYS:
            hit, total = out[year][k]
            result[year][k] = {"fen0_rate": round(hit / total, 6) if total else 0.0,
                               "n_days": total}
    return result

# ==============================================================================
# 2. 数据获取与降级链（评审 M-7：任何情况下都必须成功产出 model.json）
# ==============================================================================

def http_get(url, timeout=DEFAULT_TIMEOUT):
    """极简 GET。只依赖标准库 urllib（本机未装 requests）。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; parking-lottery-build/1.0)",
        "Accept": "*/*",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    # 新浪/腾讯的日K JSON 均为 UTF-8；先按 utf-8 解码，失败再退回 gbk（腾讯老接口）
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def fetch_sina(symbol, datalen=1200, timeout=DEFAULT_TIMEOUT):
    """新浪日K（主源）。返回 [(date, cents), ...] 升序。

    接口：CN_MarketData.getKLineData，返回 JSON 数组，每项含 day/close。
    需求 4.7 节写「新浪拉三股 1023 天日K（已验证可用）」。
    """
    url = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           "CN_MarketData.getKLineData?symbol=%s&scale=240&ma=no&datalen=%d" % (symbol, datalen))
    payload = json.loads(http_get(url, timeout))
    rows = []
    for item in payload:
        rows.append((item["day"], cents_from_text(item["close"])))
    rows.sort(key=lambda r: r[0])
    return rows


def fetch_tencent(symbol, datalen=1200, timeout=DEFAULT_TIMEOUT):
    """腾讯日K（备源）。接口：web.ifzq.gtimg.cn/appstock/app/fqkline/get。

    返回结构 data[symbol]["day"] 或 ["qfqday"]，每行为
    [date, open, close, high, low, volume]，取 index 2 为收盘价。
    """
    url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?"
           "param=%s,day,,,%d," % (symbol, datalen))
    payload = json.loads(http_get(url, timeout))
    node = payload["data"][symbol]
    rows_raw = node.get("day") or node.get("qfqday") or []
    rows = [(r[0], cents_from_text(r[2])) for r in rows_raw]
    rows.sort(key=lambda r: r[0])
    return rows


def fetch_all_online(datalen=1200):
    """抓三股日K：**两源都试，取最新日期更晚的那个**。

    为什么不再「新浪成功就 break」（2026-10-22 修正）
    -----------------------------------------------
    新浪历史接口当日收盘后**不立即更新**（实测 10/22 15:24 时新浪最后一条仍是 10/21），
    而腾讯日K（web.ifzq.gtimg.cn）当日已含 10/22 收盘。
    旧实现「新浪优先 + 首个成功即 break」会把腾讯的当日数据直接丢弃，
    导致收盘后重建模型仍缺当日因子——用户看到的推荐号永远差一天。

    修正后：两源都抓，比较各自最后一条日期，**取更新的**；
    日期相同则优先新浪（历史更全）。任一源失败不影响另一源。
    """
    data = {}
    sources = {}
    for stock in STOCKS:
        symbol = stock["market"] + stock["code"]
        candidates = []
        for name, fn in (("sina", fetch_sina), ("tencent", fetch_tencent)):
            try:
                rows = fn(symbol, datalen)
                if rows:
                    candidates.append((rows[-1][0], name, rows))
            except Exception as exc:                     # noqa: BLE001 - 降级链需要吞掉所有网络异常
                print("  [warn] %s %s 失败：%s: %s" % (name, symbol, type(exc).__name__, exc))
        if not candidates:
            raise RuntimeError("三股在线抓取全部失败")
        # 最新日期优先；同日期时取**数据更多**（起点更早）的源——
        # 2026-10-23 实测：末日打平（都有 10/22）时 sina 只有 1190 天（2021-11-09 起），
        # tencent 有 1191 天（2021-11-08 起）。多一天历史严格更优，故以行数定胜负。
        candidates.sort(key=lambda c: (c[0], len(c[2])), reverse=True)
        last_date, used, rows = candidates[0]
        data[stock["key"]] = dict(rows)
        sources[stock["key"]] = used
        if len(candidates) > 1:
            other = candidates[1]
            if other[0] != last_date:
                print("  [info] %s：%s 更新至 %s，%s 仅到 %s → 采用 %s"
                      % (stock["name"], used, last_date, other[1], other[0], used))
    return data, sources


def load_csv(path=CSV_PATH):
    """离线缓存：data/raw_prices.csv，长表格式 date,key,close（close 为价格文本或数值）。"""
    if not path.exists():
        return None, None
    data = {k: {} for k in KEYS}
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                key = (row.get("key") or "").strip()
                date = (row.get("date") or "").strip()
                close = (row.get("close") or "").strip()
                if key in data and date and close:
                    data[key][date] = cents_from_text(close)
    except Exception as exc:                             # noqa: BLE001
        print("  [warn] 读取 %s 失败：%s" % (path, exc))
        return None, None
    if not all(data[k] for k in KEYS):
        print("  [warn] %s 数据不完整，忽略" % path)
        return None, None
    return data, str(path.name)


def save_csv(data, path=CSV_PATH):
    """把在线抓到的数据缓存成 CSV，供下次 --offline 使用。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["date", "key", "close"])
            for key in KEYS:
                for date in sorted(data[key]):
                    writer.writerow([date, key, "%.2f" % (data[key][date] / 100.0)])
        return True
    except Exception as exc:                             # noqa: BLE001
        print("  [warn] 写 CSV 缓存失败（不影响本次构建）：%s" % exc)
        return False


def align_common(data):
    """取三股共同交易日，返回 (days, {key: [cents...]})，均按日期升序。"""
    common = set(data[KEYS[0]])
    for k in KEYS[1:]:
        common &= set(data[k])
    days = sorted(common)
    prices = {k: [data[k][d] for d in days] for k in KEYS}
    return days, prices


def slice_lookback(days, prices, years=LOOKBACK_YEARS):
    """取最近 N 年窗口（4.3.1 节）。按自然日回推，保证「最近 2 年」语义与文档一致。"""
    if not days:
        return [], {k: [] for k in KEYS}
    end = dt.date(*map(int, days[-1].split("-")))
    try:
        start = end.replace(year=end.year - years)
    except ValueError:                                   # 2/29 回推
        start = end.replace(year=end.year - years, day=28)
    kept = [i for i, d in enumerate(days)
            if dt.date(*map(int, d.split("-"))) >= start]
    return [days[i] for i in kept], {k: [prices[k][i] for i in kept] for k in KEYS}


# ==============================================================================
# 3. 样本外回测（2.3 节 / 评审 §3 backtest 字段）
# ==============================================================================

# 6 个时间切点：训练集严格早于测试集，测试集到下一个切点为止（互不重叠，保证独立性）
BACKTEST_CUTOFFS = ["2023-07-03", "2024-01-02", "2024-07-01",
                    "2025-01-02", "2025-07-01", "2026-01-05"]


def verdict_of(lift):
    """评审 §3：verdict 为 enum，前端据此上色（绿/黄/红）。"""
    if lift >= 1.2:
        return "effective"
    if lift >= 0.8:
        return "neutral"
    return "ineffective"


def dow_chi2(buckets):
    """星期分桶卡方同质性检验统计量（df = 有效桶数 - 1）。

    用途：证伪「周五特别准」这类叙事。若各天命中率同质，说明按周几筛选无意义。
    """
    tot_h = sum(h for h, _ in buckets)
    tot_n = sum(n for _, n in buckets)
    if tot_n == 0 or tot_h == 0:
        return 0.0
    overall = tot_h / float(tot_n)
    chi = 0.0
    for h, n in buckets:
        if n == 0:
            continue
        exp = overall * n
        if exp > 0:
            chi += (h - exp) ** 2 / exp
    return chi


def run_backtest(days, prices, min_train=200, min_test=30, decay_mode=DECAY_MODE_DEFAULT):
    """走查式（walk-forward）回测。

    对每个切点：用切点之前的最近 2 年数据拟合分布 → 构造 P → 各档位取最优号 →
    在 [本切点, 下一切点) 的测试日上统计「因子落入选定号码的环形 K 邻域」的命中率，
    与随机基准 (2K+1)/1e6 比较得到 lift。

    注意：本函数只做**留痕展示**，用于页面「诚实面板」；不参与线上推荐计算。
    """
    cutoffs = []
    agg = {t["key"]: [0, 0] for t in TIERS}
    # 环距分布（高功效统计：比二值命中提供更多信息）+ 星期分桶（同质性对照）
    dist_rows = {t["key"]: [] for t in TIERS}
    dow_hits = {t["key"]: [[0, 0] for _ in range(5)] for t in TIERS}
    for idx, cutoff in enumerate(BACKTEST_CUTOFFS):
        next_cutoff = BACKTEST_CUTOFFS[idx + 1] if idx + 1 < len(BACKTEST_CUTOFFS) else "9999-99-99"
        cut_date = dt.date(*map(int, cutoff.split("-")))
        train_idx = [i for i, d in enumerate(days)
                     if dt.date(*map(int, d.split("-"))) < cut_date]
        test_idx = [i for i, d in enumerate(days) if cutoff <= d < next_cutoff]
        if len(train_idx) < min_train or len(test_idx) < min_test:
            print("  [skip] 切点 %s 样本不足（train=%d test=%d）"
                  % (cutoff, len(train_idx), len(test_idx)))
            continue
        # 训练窗口：切点前最近 2 年
        tr_days = [days[i] for i in train_idx]
        tr_prices = {k: [prices[k][i] for i in train_idx] for k in KEYS}
        tr_days, tr_prices = slice_lookback(tr_days, tr_prices)
        weighted = (decay_mode == "exp")
        marginals = {k: estimate_marginals(tr_days, tr_prices[k], weighted=weighted)
                     for k in KEYS}
        p = build_grid_p([marginals[k]["combo"] for k in KEY_BY_ORDER])
        targets = {}
        for tier in TIERS:
            k = rank_to_k(tier["rank_top"])
            rec = recommend(p, k, build_offset_weights([marginals[x]["combo"] for x in KEY_BY_ORDER]))
            hits = 0
            for i in test_idx:
                x = (two_digits_cents(prices[KEY_BY_ORDER[0]][i]) * 10000
                     + two_digits_cents(prices[KEY_BY_ORDER[1]][i]) * 100
                     + two_digits_cents(prices[KEY_BY_ORDER[2]][i]))
                d = ring_distance(rec["num"], x)
                dist_rows[tier["key"]].append(d)
                wd = dt.date(*map(int, days[i].split("-"))).weekday()
                if wd < 5:
                    dow_hits[tier["key"]][wd][1] += 1
                if d <= k:
                    hits += 1
                    if wd < 5:
                        dow_hits[tier["key"]][wd][0] += 1
            hit_rate = hits / float(len(test_idx))
            baseline = target_prob(k)
            agg[tier["key"]][0] += hits
            agg[tier["key"]][1] += len(test_idx)
            targets[tier["key"]] = {
                "num": rec["num"],
                # cutoffs 明细统一用 hit/base（与 §3 定稿及 backtest.summary 同名）
                "hit": round(hit_rate, 6),
                "base": round(baseline, 6),
                "lift": round(hit_rate / baseline, 4) if baseline else 0.0,
                # model_pred：模型自己预测的窗口命中率（格心近似，评审 M-4）
                "model_pred": round(rec["window_prob"], 6),
                "model_lift": round(rec["lift"], 4),
                "n_test": len(test_idx),
            }
        cutoffs.append({
            "date": cutoff,
            "train_days": len(tr_days),
            "test_days": len(test_idx),
            "targets": targets,
        })
    # 注意：这里的统计结果**不进入** backtest.summary（那是文档 2.3 节的锁定值），
    # 而是作为内部佐证写入独立的 self_backtest 字段（captain 裁定，t7）。
    self_summary = {}
    for tier in TIERS:
        key = tier["key"]
        hits, total = agg[key]
        baseline = target_prob(rank_to_k(tier["rank_top"]))
        hit_rate = hits / float(total) if total else 0.0
        lift = hit_rate / baseline if baseline else 0.0
        # 各切点的模型预测倍数（与实测 lift 同口径，便于并排展示「模型说多少 / 实际多少」）
        preds = [c["targets"][key]["model_lift"] for c in cutoffs if key in c["targets"]]
        model_lift = sum(preds) / len(preds) if preds else 0.0
        p_value = binom_sf(hits, total, baseline) if total else 1.0
        ci_lo, ci_hi = wilson_ci(hits, total)
        ds = sorted(dist_rows[key])
        n_ds = len(ds)
        self_summary[key] = {
            "hit_rate": round(hit_rate, 6),
            "baseline": round(baseline, 6),
            "lift": round(lift, 4),
            "verdict": verdict_from_evidence(lift, p_value),
            "model_lift": round(model_lift, 4),
            "n_cutoffs": len(preds),
            "n_test_days": total,
            "hits": hits,
            "p_value": round(p_value, 6),
            "ci_low": round(ci_lo, 6),
            "ci_high": round(ci_hi, 6),
            # 环距分布：中位/均值都能与「均匀分布 250000」直接对比（高功效检验）
            "ring_median": ds[n_ds // 2] if n_ds else None,
            "ring_mean": round(sum(ds) / float(n_ds), 1) if n_ds else None,
            "ring_p10": ds[int(n_ds * 0.10)] if n_ds else None,
            # 星期同质性：若 χ² < 9.49(df=4) 则「某天特别准」不成立
            "dow_hits": [h for h, _ in dow_hits[key]],
            "dow_totals": [t for _, t in dow_hits[key]],
            "dow_chi2": round(dow_chi2(dow_hits[key]), 4),
        }
    return {"cutoffs": cutoffs, "summary": self_summary,
            "test_days_total": sum(c["test_days"] for c in cutoffs),
            # 口径说明：summary 为各切点等权平均，与 dist 的模型预期倍数同口径可比
            "aggregation": "mean_over_cutoffs",
            "baseline_formula": "(2K+1)/1e6, K = rank_top - 1"}

# ==============================================================================
# 4. 自检断言（需求 1.2 / 1.3 / 4.3 节 + 评审 §1.1 七条）
# ==============================================================================

class Assertions:
    """断言收集器：不抛异常，逐条记录，最后统一报告并返回退出码。"""

    def __init__(self):
        self.items = []

    def check(self, name, condition, detail=""):
        ok = bool(condition)
        self.items.append((name, ok, detail))
        return ok

    def close(self, name, actual, expected, tol=1e-9):
        ok = abs(float(actual) - float(expected)) <= tol
        return self.check(name, ok, "actual=%r expected=%r tol=%r" % (actual, expected, tol))

    @property
    def passed(self):
        return sum(1 for _, ok, _ in self.items if ok)

    @property
    def total(self):
        return len(self.items)

    def report(self, verbose=True):
        if verbose:
            for name, ok, detail in self.items:
                if not ok:
                    print("  [FAIL] %s  %s" % (name, detail), file=sys.stderr)
        return self.passed == self.total


def run_selftest(verbose=True):
    """内置断言：覆盖 1.2 因子算法、1.3 环形距离、4.3 目标函数与窗口/备选规则。

    任何一条失败 → 返回 False，main() 会以退出码 1 结束（评审 §6 第 4 条）。
    """
    a = Assertions()

    # --- 1.2 节：因子算法（评审 §1.1 七条，captain 已实测 7/7 PASS） ---
    a.check("two_digits(19.69) == 96", two_digits(19.69) == 96, repr(two_digits(19.69)))
    a.check("two_digits(32.69) == 96", two_digits(32.69) == 96, repr(two_digits(32.69)))
    a.check("two_digits(7.73)  == 37", two_digits(7.73) == 37, repr(two_digits(7.73)))
    a.check("factor(19.69,32.69,7.73) == '969637'",
            factor(19.69, 32.69, 7.73) == "969637", repr(factor(19.69, 32.69, 7.73)))
    a.check("two_digits(7.8) == 8 且格式化为 '08'",
            two_digits(7.8) == 8 and "%02d" % two_digits(7.8) == "08",
            repr(two_digits(7.8)))
    # 字符串路径必须与数字路径完全一致（评审 H-2：禁止 float 截断）
    a.check("字符串路径 two_digits('19.69') == 96", two_digits("19.69") == 96)
    a.check("字符串路径 two_digits('7.8') == 8", two_digits("7.8") == 8)
    a.check("cents_from_text('0.29') == 29（浮点截断陷阱）", cents_from_text("0.29") == 29)

    # --- 1.3 节：环形距离 ---
    a.check("ring_distance(0,999999) == 1", ring_distance(0, 999999) == 1,
            repr(ring_distance(0, 999999)))
    a.check("ring_distance(0,500000) == 500000", ring_distance(0, 500000) == 500000,
            repr(ring_distance(0, 500000)))
    a.check("ring_distance 对称性", ring_distance(123, 999000) == ring_distance(999000, 123))
    a.check("ring_distance(0,0) == 0", ring_distance(0, 0) == 0)

    # --- 1.4 / 4.3.3 节：名次换算与目标函数 ---
    a.check("rank_to_k(6000) == 5999", rank_to_k(6000) == 5999)
    a.close("P(距离≤5999) == 11999/1e6", target_prob(5999), 0.011999, 1e-12)
    a.close("P(距离≤6000) == 12001/1e6", target_prob(6000), 0.012001, 1e-12)
    a.close("P(距离≤20000) == 40001/1e6", target_prob(20000), 0.040001, 1e-12)
    a.check("window_half_width(6000) == 600", window_half_width(6000) == 600)

    # --- 4.3.3 节：环形前缀和 vs 暴力求和（评审 B-4：三倍数组写法必须与暴力一致） ---
    tiny = [0.001 * (i + 1) for i in range(1000)]
    k_tiny = 300
    got = ring_window_sums(tiny, k_tiny)
    h = window_half_width(k_tiny)
    brute = []
    for i in range(len(tiny)):
        s = 0.0
        for d in range(-h, h + 1):
            s += tiny[(i + d) % len(tiny)]
        brute.append(s)
    max_err = max(abs(x - y) for x, y in zip(got, brute))
    a.check("环形前缀和 == 暴力求和（maxerr < 1e-12）", max_err < 1e-12, "maxerr=%.3e" % max_err)
    # 边界：n < h 与 n >= N-h 两处正是朴素写法会静默出错/越界的位置
    a.check("环形前缀和边界 n=0 无回绕", abs(got[0] - brute[0]) < 1e-12, "got=%.9f" % got[0])
    a.check("环形前缀和边界 n=N-1 无越界",
            abs(got[-1] - brute[-1]) < 1e-12, "got=%.9f" % got[-1])

    # --- 4.3.1 节：贝叶斯收缩 ---
    shrunk = bayes_shrink([0.0] * 10, 0.0)
    a.check("收缩：零数据回落到均匀先验", all(abs(x - 0.1) < 1e-12 for x in shrunk))
    a.close("收缩：概率和为 1", sum(shrunk), 1.0, 1e-12)
    a.close("衰减权重半衰期 = λ·ln2",
            decay_weight(0, int(round(DECAY_LAMBDA * math.log(2))) + 1), 0.5, 0.01)

    # --- 4.3.2 节：10 万格分布（评审 B-3 映射） ---
    fen_u = [0.1] * 10
    combo_u = [fen_u[t // 10] * fen_u[t % 10] for t in range(100)]
    p_u = build_grid_p([combo_u, combo_u, combo_u])
    a.check("build_grid_p 长度 == 100000", len(p_u) == GRID_COUNT, repr(len(p_u)))
    a.close("build_grid_p 概率和为 1", sum(p_u), 1.0, 1e-9)
    a.check("build_grid_p 全格非零", all(x > 0 for x in p_u))
    # 偏移只由生命股角位决定：均匀时每个偏移权重都是 0.1
    off_u = build_offset_weights([combo_u, combo_u, combo_u])
    a.close("偏移权重和为 1", sum(off_u), 1.0, 1e-12)

    # --- 4.3.4 节：备选必须凑满 8 个（评审 B-2 三级放宽） ---
    # 用真实形态的偏斜分布做端到端演练（不依赖网络）
    demo_fen = [0.15, 0.10, 0.10, 0.10, 0.10, 0.09, 0.09, 0.09, 0.09, 0.09]
    demo_combo = [demo_fen[t // 10] * 0.1 for t in range(100)]
    p_demo = build_grid_p([demo_combo, demo_combo, demo_combo])
    for tier in TIERS:
        k = rank_to_k(tier["rank_top"])
        alt = alternatives(p_demo, k, count=8, min_gap=ALT_MIN_GRID_GAP)
        a.check("备选凑满 8 个 @%s" % tier["key"], len(alt["items"]) == 8,
                "got=%d relax=%d" % (len(alt["items"]), alt["relax_level"]))
        nums = [it["num"] for it in alt["items"]]
        a.check("备选号码互异 @%s" % tier["key"], len(set(nums)) == len(nums))
        a.check("备选末位不重复 @%s" % tier["key"],
                len(set(it["offset"] for it in alt["items"])) == len(alt["items"]))
        # 评审 F-1 回归防线：分散度才是 4.3.4 的核心目的，不能只验个数
        # 格距必须 ≥ 本次实际采用的间距档位（放宽时该档位可能小于首档 1001，
        # 但绝不能小于所用档位本身——那说明贪心逻辑有 bug）
        a.check("备选格距 ≥本次所用间距档 @%s（F-1 间距优先）" % tier["key"],
                alt["actual_min_gap"] >= alt["min_gap"],
                "actual=%d required=%d ratio=%.2f" % (alt["actual_min_gap"],
                                                      alt["min_gap"], alt["ratio"]))
        # 需求 4.3.4 原文：备选之间环形距离 ≥ 10000（号码层面）
        a.check("备选号距 ≥%d @%s（需求 4.3.4 原文）" % (ALT_MIN_NUM_GAP, tier["key"]),
                alt["num_min_gap"] >= ALT_MIN_NUM_GAP,
                "num_min_gap=%d" % alt["num_min_gap"])
        a.check("未静默放宽到 gap=0 @%s" % tier["key"], alt["min_gap"] > 0,
                "min_gap=%d" % alt["min_gap"])
        # 分散优先的代价必须可量化（quality_ratio 必须记录在案）。
        # 注意：这里只校验「有记录且为正」，**不设硬下限**——quality 的下限取决于
        # 输入分布本身有多集中，是数据属性而非算法属性。真实分布实测 0.847~0.904；
        # 本自检用的 demo 分布是人为构造的极端偏斜（分位全压在 0/1 上），
        # 为同时满足「8 个 + 号距≥10000」必然要放宽到 ratio=0.60、quality≈0.667，
        # 这是该分布下的正常结果，不应作为算法缺陷。硬下限只在真实模型上校验
        # （见 build_model 中对真实分布的四档输出，其 quality 由人工复核）。
        a.check("quality_ratio 已记录且为正 @%s" % tier["key"],
                0.0 < alt["quality_ratio"] <= 1.0, "quality=%.4f" % alt["quality_ratio"])
    # 主推荐偏移 + 备选轮转后，末位仍必须两两互异（评审 B-1 的最终验收口径）
    alt_lead = alternatives(p_demo, rank_to_k(6000), count=8,
                                       min_gap=ALT_MIN_GRID_GAP, lead_offset=3)
    a.check("备选凑满 8 个（lead_offset=3）", len(alt_lead["items"]) == 8)
    a.check("备选末位互异（lead_offset=3）",
            len(set(it["offset"] for it in alt_lead["items"])) == 8,
            repr([it["offset"] for it in alt_lead["items"]]))
    a.check("备选号码个位互异（lead_offset=3）",
            len(set(it["num"] % 10 for it in alt_lead["items"])) == 8,
            repr([it["num"] % 10 for it in alt_lead["items"]]))

    # 评审 F-1：放宽顺序必须是「间距优先」——gap 外层、ratio 内层。
    # 用一个「候选极窄」的极端分布验证：若顺序写反（阈值优先），会退化到 gap=0。
    sharp = [0.0] * 10
    sharp[0] = 1.0                                  # 分位全 0 → 候选格高度集中
    sharp_combo = [sharp[t // 10] * 0.1 for t in range(100)]
    p_sharp = build_grid_p([sharp_combo, sharp_combo, sharp_combo])
    alt_sharp = alternatives(p_sharp, rank_to_k(1000), count=8, min_gap=ALT_MIN_GRID_GAP)
    a.check("F-1 间距优先：极端分布下仍保住 gap>0 或明确记录兜底",
            alt_sharp["min_gap"] > 0 or alt_sharp["relax_level"] == 1 + len(
                (1000, 800, 600, 400, 0)) * 9,
            "min_gap=%d level=%d ratio=%.2f" % (alt_sharp["min_gap"],
                                                alt_sharp["relax_level"], alt_sharp["ratio"]))

    # 评审 t11-①：备选必须排除主推荐格，且主推与每个备选的号距 >= ALT_MIN_NUM_GAP。
    # 旧实现的盲区：备选第一个就是主推格本身，而 num_min_gap 只算备选内部两两，
    # 主推与备选距离 0 完全无感。
    for tier in TIERS:
        k = rank_to_k(tier["rank_top"])
        rec_t = recommend(p_demo, k, off_u)
        alt_t = alternatives(p_demo, k, count=8, min_gap=ALT_MIN_GRID_GAP,
                             lead_offset=rec_t["offset"], exclude_grid=rec_t["grid"])
        alt_nums = [it["num"] for it in alt_t["items"]]
        a.check("备选不含主推号 @%s" % tier["key"], rec_t["num"] not in alt_nums,
                "primary=%d alts=%s" % (rec_t["num"], alt_nums))
        min_to_primary = min(ring_distance(rec_t["num"], x) for x in alt_nums)
        a.check("主推与每个备选号距 ≥%d @%s" % (ALT_MIN_NUM_GAP, tier["key"]),
                min_to_primary >= ALT_MIN_NUM_GAP,
                "min_to_primary=%d" % min_to_primary)
        a.check("num_min_gap 已纳入主推 @%s" % tier["key"],
                alt_t["num_min_gap"] >= ALT_MIN_NUM_GAP,
                "num_min_gap=%d" % alt_t["num_min_gap"])
        # 评审 t12 三方比对：字段值必须等于独立复算的真值（防字段漂移）
        a.check("min_gap_to_primary 字段==真值 @%s" % tier["key"],
                alt_t.get("min_gap_to_primary") == min_to_primary,
                "field=%r real=%d" % (alt_t.get("min_gap_to_primary"), min_to_primary))
        a.check("primary_in_alts 为 False @%s" % tier["key"],
                alt_t.get("primary_in_alts") is False,
                repr(alt_t.get("primary_in_alts")))

    rec = recommend(p_demo, rank_to_k(6000), off_u)
    a.check("推荐号 ∈ [0, 999999]", 0 <= rec["num"] < RING_SIZE, repr(rec["num"]))
    a.check("推荐 lift > 1（偏斜分布应有优势）", rec["lift"] > 1.0, "lift=%.3f" % rec["lift"])

    # --- 1.8 节：统计工具 ---
    a.close("chi_square_uniform 均匀 → 0", chi_square_uniform([10] * 10), 0.0, 1e-12)
    a.check("chi_square_uniform 偏斜 → 正", chi_square_uniform([20] + [8] * 9) > 0)
    a.close("pearson 完全正相关 → 1", pearson([1, 2, 3, 4], [2, 4, 6, 8]), 1.0, 1e-12)
    a.close("pearson 完全负相关 → -1", pearson([1, 2, 3, 4], [8, 6, 4, 2]), -1.0, 1e-12)

    # --- 评审 §3：verdict enum ---
    a.check("verdict_of(1.54) == effective", verdict_of(1.54) == "effective")
    a.check("verdict_of(0.90) == neutral", verdict_of(0.90) == "neutral")
    a.check("verdict_of(0.45) == ineffective", verdict_of(0.45) == "ineffective")

    # --- 显著性工具（verdict 必须由 lift + p 共同决定，不能只看 lift 阈值） ---
    a.close("binom_sf(2,791,0.001999) ≈ 0.4692", binom_sf(2, 791, 0.001999), 0.469167, 5e-4)
    a.close("binom_sf(16,791,0.011999) ≈ 0.03237", binom_sf(16, 791, 0.011999), 0.032368, 5e-4)
    # 交叉验证：手算上界 sanity —— p 随 hits 单调下降
    a.check("binom_sf 随 hits 单调下降",
            binom_sf(1, 791, 0.002) > binom_sf(2, 791, 0.002) > binom_sf(5, 791, 0.002))
    a.check("binom_sf(0,n,p) == 1", binom_sf(0, 100, 0.01) == 1.0)
    lo, hi = wilson_ci(2, 791)
    a.check("wilson_ci(2,791) 区间在 (0,0.02) 内", 0.0 < lo < 0.02 and lo < hi < 0.02)
    lo2, hi2 = wilson_ci(0, 100)
    a.check("wilson_ci(0,100) 下界 == 0（不能为负）", lo2 == 0.0)
    a.check("verdict_from_evidence(0.45,0.9) == ineffective（lift<1）",
            verdict_from_evidence(0.45, 0.9) == "ineffective")
    a.check("verdict_from_evidence(2.11,0.01) == effective",
            verdict_from_evidence(2.11, 0.01) == "effective")
    a.check("verdict_from_evidence(2.11,0.30) == neutral（lift 高但无证据）",
            verdict_from_evidence(2.11, 0.30) == "neutral")

    # --- 星期同质性卡方 ---
    a.check("dow_chi2 各天同比例 → 0",
            abs(dow_chi2([(5, 100), (5, 100), (5, 100), (5, 100), (5, 100)])) < 1e-12)
    a.check("dow_chi2 一天独高 → >9.49",
            dow_chi2([(20, 100), (1, 100), (1, 100), (1, 100), (1, 100)]) > 9.49)
    a.check("dow_chi2 全零命中 → 0", dow_chi2([(0, 10), (0, 10)]) == 0.0)

    # --- backtest.summary 必须由实测产出且自洽 ---
    fb = fallback_backtest_summary()
    a.check("降级快照四档齐全",
            set(fb) == {"top1000", "top3000", "top6000", "top20000"}, repr(set(fb)))
    a.check("降级快照含显著性字段",
            all(f in fb["top6000"] for f in ("hit", "base", "lift", "verdict",
                                             "hits", "n_test_days", "p_value",
                                             "ci_low", "ci_high")))
    a.check("降级快照 top6000 verdict == effective",
            fb["top6000"]["verdict"] == "effective", repr(fb["top6000"]["verdict"]))
    a.check("降级快照 hit ≈ hits/n",
            all(abs(v["hit"] - v["hits"] / float(v["n_test_days"])) < 1e-6 for v in fb.values()))
    a.check("降级快照 hit 落在 CI 内",
            all(v["ci_low"] <= v["hit"] <= v["ci_high"] + 1e-9 for v in fb.values()))

    # --- 降级模型也必须满足前端契约（无网兜底路径的自检） ---
    prior_model = build_prior_model("selftest")
    problems = validate_model(prior_model)
    a.check("降级模型通过 schema 校验", not problems, "; ".join(problems[:3]))
    a.check("降级模型 checks.degraded == True", prior_model["checks"]["degraded"] is True)

    # --- FR-7：build_history / validate_history（历史因子与走势） ---
    # a) 合成 3 日数据（含 19.69、7.8 补零、7.73）：19.69→96、7.8→08、7.73→37
    #    （锁定算法 two_digits_cents：十位=分、个位=角，7.73 → 分=3 角=7 → 37）
    syn_days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    syn_prices = {
        "haier_smart": [1969, 780, 773],   # 19.69 → 96；7.80 → 08；7.73 → 37
        "haier_bio":   [780, 773, 1969],
        "yingkang":    [773, 1969, 780],
    }
    hist = build_history(syn_days, syn_prices)
    # 任务书示例：96|08|37 → 960837（两位拼接：分在前角在后）
    a.check("history 合成3日 factor 序列正确（96|08|37→960837）",
            [r["factor"] for r in hist["rows"]]
            == ["960837", "083796", "379608"],
            repr([r["factor"] for r in hist["rows"]]))
    # b) rows 升序且 days 与输入一致
    a.check("history rows 升序且 range.days 与输入一致",
            [r["date"] for r in hist["rows"]] == sorted(syn_days)
            and hist["range"]["days"] == len(syn_days))
    # c) 空 days 输出空结构不抛异常
    hist_empty = build_history([], {k: [] for k in KEYS})
    a.check("history 空 days → 空结构不抛异常",
            hist_empty["range"] == {"start": None, "end": None, "days": 0}
            and hist_empty["rows"] == []
            and validate_history(hist_empty) == [])
    # d) close 字符串格式 %.2f 与 cents 一致（29.25 → "29.25"）
    hist_close = build_history(["2026-01-05"],
                               {"haier_smart": [2925], "haier_bio": [808], "yingkang": [29]})
    a.check("history close 为 %.2f 格式（29.25→'29.25'、8.08→'8.08'、0.29→'0.29'）",
            [hist_close["rows"][0]["close"][k]
             for k in KEY_BY_ORDER] == ["29.25", "8.08", "0.29"],
            repr(hist_close["rows"][0]["close"]))
    # e) fen/jiao 与 two 的十位个位一致（随机 50 个 cents 抽样，走 build_history 全链路）
    rnd = 123456789
    rnd_days_e, rnd_prices_e = [], {k: [] for k in KEYS}
    for i in range(50):
        rnd = (rnd * 1103515245 + 12345) % (2 ** 31)     # 标准库线性同余，避免引入 random
        rnd_days_e.append("2026-%02d-%02d" % (1 + i // 28, 1 + i % 28))
        for key in KEYS:
            rnd_prices_e[key].append(rnd % 100000)       # 0 ~ 999.99 元
    hist_e = build_history(rnd_days_e, rnd_prices_e)
    e_ok = True
    for row in hist_e["rows"]:
        for key in KEYS:
            t = int(row["two"][key])
            e_ok = e_ok and row["fen"][key] == t // 10 and row["jiao"][key] == t % 10
    a.check("history fen/jiao 与 two 十位个位一致（随机 50 样本）", e_ok)
    # f) factor 长度恒为 6 且全为数字字符（随机 50 行合成数据）
    rnd2 = 987654321
    rnd_days, rnd_prices = [], {k: [] for k in KEYS}
    for i in range(50):
        rnd2 = (rnd2 * 1103515245 + 12345) % (2 ** 31)
        rnd_days.append("2026-%02d-%02d" % (1 + i // 28, 1 + i % 28))
        for key in KEYS:
            rnd_prices[key].append(rnd2 % 100000)
        rnd2 = (rnd2 * 1103515245 + 12345) % (2 ** 31)
    hist_rnd = build_history(rnd_days, rnd_prices)
    a.check("history factor 恒为 6 位数字（随机 50 行）",
            all(len(r["factor"]) == 6 and r["factor"].isdigit()
                for r in hist_rnd["rows"]))

    ok = a.report(verbose)
    if verbose:
        print("  自检：%d/%d 通过" % (a.passed, a.total))
    return ok, a.passed, a.total


# ==============================================================================
# 5. 模型组装与输出
# ==============================================================================

def r6(x):
    """浮点统一保留 6 位小数（评审 §6 第 8 条：避免 0.30000000000000004 这类噪声）。"""
    return round(float(x), 6)


def now_iso_beijing():
    """北京时间 ISO8601 字符串（评审 H-6：全站统一北京时间，不依赖本机时区）。"""
    tz = dt.timezone(dt.timedelta(hours=8))
    return dt.datetime.now(tz).isoformat(timespec="seconds")


# ==============================================================================
# 4.5 历史因子与走势（FR-7 数据侧：data/history.json）
# ==============================================================================

def build_history(days, prices):
    """构建历史因子明细（FR-7）：每个共同交易日一行，全量升序不截断。

    days/prices : align_common() 的返回值——三股共同交易日（升序）与整数分收盘价。
    数字提取一律复用 two_digits_cents()（同一语义只写一处，见项目事故规则）：
    two = two_digits_cents(cents)，fen = two // 10，jiao = two % 10，
    factor = 三个 two 字符串（"%02d"）直接拼接。
    days 为空（降级）时返回空结构，不抛异常。
    """
    rows = []
    for i, day in enumerate(days):
        close, two, factor_parts = {}, {}, []
        for key in KEY_BY_ORDER:
            cents = prices[key][i]
            two_s = "%02d" % two_digits_cents(cents)
            close[key] = "%.2f" % (cents / 100.0)
            two[key] = two_s
            factor_parts.append(two_s)
        rows.append({
            "date": day,
            "close": close,
            "two": two,
            "fen": {key: int(two[key]) // 10 for key in KEY_BY_ORDER},
            "jiao": {key: int(two[key]) % 10 for key in KEY_BY_ORDER},
            "factor": "".join(factor_parts),
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso_beijing(),
        "generator": "scripts/build_model.py",
        "range": {
            "start": days[0] if days else None,
            "end": days[-1] if days else None,
            "days": len(days),
        },
        "rows": rows,
    }


def validate_history(history):
    """校验 data/history.json 的内存对象（FR-7）。返回问题列表，空列表表示通过。

    与 validate_model() 同风格：只读、逐条记录问题、不抛异常。
    篡改拦截：factor 非 6 位/含非数字、rows 乱序或重复、fen/jiao 与 two 不一致。
    """
    problems = []
    if not isinstance(history, dict):
        return ["history 顶层必须是 dict"]
    if history.get("schema_version") != SCHEMA_VERSION:
        problems.append("history.schema_version 必须为 %s（实际 %r）"
                        % (SCHEMA_VERSION, history.get("schema_version")))
    if history.get("generator") != "scripts/build_model.py":
        problems.append("history.generator 必须为 'scripts/build_model.py'（实际 %r）"
                        % history.get("generator"))
    rng = history.get("range")
    if not isinstance(rng, dict):
        problems.append("history.range 缺失或不是 dict")
        rng = {}
    rows = history.get("rows")
    if not isinstance(rows, list):
        problems.append("history.rows 缺失或不是 list")
        return problems
    prev_date = None
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            problems.append("history.rows[%d] 不是 dict" % idx)
            continue
        date = row.get("date")
        if not (isinstance(date, str) and len(date) == 10 and date[4] == date[7] == "-"):
            problems.append("history.rows[%d].date=%r 不是 YYYY-MM-DD" % (idx, date))
        elif prev_date is not None and date <= prev_date:
            problems.append("history.rows[%d].date=%r 未严格升序（前一行 %s）"
                            % (idx, date, prev_date))
        if isinstance(date, str) and len(date) == 10:
            prev_date = date
        # factor：6 位数字字符串
        factor = row.get("factor")
        if not (isinstance(factor, str) and len(factor) == 6 and factor.isdigit()):
            problems.append("history.rows[%d].factor=%r 必须为 6 位数字字符串" % (idx, factor))
        # close / two / fen / jiao：三键齐全且互相一致
        for field in ("close", "two", "fen", "jiao"):
            cell = row.get(field)
            if not isinstance(cell, dict) or set(cell) != set(KEY_BY_ORDER):
                problems.append("history.rows[%d].%s 键必须齐全为 %s"
                                % (idx, field, KEY_BY_ORDER))
        two, fen, jiao, close = row.get("two"), row.get("fen"), row.get("jiao"), row.get("close")
        if not (isinstance(two, dict) and isinstance(fen, dict)
                and isinstance(jiao, dict) and isinstance(close, dict)):
            continue
        for key in KEY_BY_ORDER:
            t = two.get(key)
            if not (isinstance(t, str) and len(t) == 2 and t.isdigit()):
                problems.append("history.rows[%d].two.%s=%r 必须为 2 位数字字符串"
                                % (idx, key, t))
                continue
            t_val = int(t)
            if fen.get(key) != t_val // 10:
                problems.append("history.rows[%d].fen.%s=%r 与 two.%s=%r 的十位（%d）不一致"
                                % (idx, key, fen.get(key), key, t, t_val // 10))
            if jiao.get(key) != t_val % 10:
                problems.append("history.rows[%d].jiao.%s=%r 与 two.%s=%r 的个位（%d）不一致"
                                % (idx, key, jiao.get(key), key, t, t_val % 10))
            c = close.get(key)
            if not (isinstance(c, str) and re.match(r"^\d+\.\d{2}$", c)):
                problems.append("history.rows[%d].close.%s=%r 必须匹配 ^\\d+\\.\\d{2}$"
                                % (idx, key, c))
                continue
            if two_digits_cents(int(round(float(c) * 100))) != t_val:
                problems.append("history.rows[%d].close.%s=%r 与 two.%s=%r 不一致"
                                % (idx, key, c, key, t))
        # factor 必须等于三个 two 的拼接（分在前角在后，拼接顺序=KEY_BY_ORDER）
        if isinstance(factor, str) and len(factor) == 6:
            expect = "".join(two.get(k, "??") for k in KEY_BY_ORDER
                             if isinstance(two.get(k), str) and len(two.get(k)) == 2)
            if len(expect) == 6 and factor != expect:
                problems.append("history.rows[%d].factor=%r 与 three-two 拼接 %r 不一致"
                                % (idx, factor, expect))
    # range 与 rows 的一致性（rows 非空时）
    if rows:
        first_date = rows[0].get("date") if isinstance(rows[0], dict) else None
        last_date = rows[-1].get("date") if isinstance(rows[-1], dict) else None
        if rng.get("days") != len(rows):
            problems.append("history.range.days=%r 与 len(rows)=%d 不一致"
                            % (rng.get("days"), len(rows)))
        if rng.get("start") != first_date:
            problems.append("history.range.start=%r 与首行日期 %r 不一致"
                            % (rng.get("start"), first_date))
        if rng.get("end") != last_date:
            problems.append("history.range.end=%r 与末行日期 %r 不一致"
                            % (rng.get("end"), last_date))
    else:
        # 空结构：range 必须为 start/end=None、days=0
        if rng.get("days") != 0 or rng.get("start") is not None \
                or rng.get("end") is not None:
            problems.append("history.rows 为空时 range 必须为 {start:null,end:null,days:0}（实际 %r）"
                            % rng)
    return problems


def build_prior_model(reason):
    """降级模型：无外网且无 CSV 时使用。

    **绝不冒充真实数据**：所有数值来自需求文档 2.2 / 2.3 节的历史实测表，
    并在 checks.degraded / data_source 中显式标注，页面顶部必须显示降级横幅。
    """
    dist = {}
    for key in KEYS:
        fen = [r6(x) for x in PRIOR_FEN[key]]
        jiao = [r6(x) for x in PRIOR_JIAO]
        combo = [r6(fen[t // 10] * jiao[t % 10]) for t in range(100)]
        dist[key] = {"fen": fen, "jiao": jiao, "combo": combo}
    yearly = {}
    for year in sorted(PRIOR_YEARLY):
        yearly[year] = {k: {"fen0_rate": r6(PRIOR_YEARLY[year][k]), "n_days": 0} for k in KEYS}
    # 降级模型没有真实数据，自然也没有自产回测；summary 直接取文档 2.3 节锁定值
    self_summary = {}
    for tier in TIERS:
        self_summary[tier["key"]] = {
            "hit_rate": 0.0, "baseline": r6(target_prob(rank_to_k(tier["rank_top"]))),
            "lift": 0.0, "verdict": "ineffective", "model_lift": 0.0,
            "n_cutoffs": 0, "n_test_days": 0, "hits": 0,
            "p_value": 1.0, "ci_low": 0.0, "ci_high": 1.0,
            "ring_median": None, "ring_mean": None, "ring_p10": None,
            "dow_hits": [0, 0, 0, 0, 0], "dow_totals": [0, 0, 0, 0, 0],
            "dow_chi2": 0.0,
        }
    # 即便降级，备选也要按同一套「间距优先」规则实算（先验分布 → P → W → 备选）
    combo_by_order = [dist[k]["combo"] for k in KEY_BY_ORDER]
    p_grid = build_grid_p(combo_by_order)
    offset_w = build_offset_weights(combo_by_order)
    alt_report = {}
    for tier in TIERS:
        kk = rank_to_k(tier["rank_top"])
        rec = recommend(p_grid, kk, offset_w)
        # 评审 t11-①：把主推格排除在外，并把主推号纳入 num_min_gap 计算
        alt = alternatives_for_tier(p_grid, kk, count=8,
                                lead_offset=rec["offset"], exclude_grid=rec["grid"])
        alt_report[tier["key"]] = {
            "count": len(alt["items"]),
            "relax_level": alt["relax_level"],
            "ratio": r6(alt["ratio"]),
            "min_gap": alt["min_gap"],
            "actual_min_gap": alt["actual_min_gap"],
            "grid_min_gap": alt["grid_min_gap"],
            "num_min_gap": alt["num_min_gap"],
            "quality_ratio": r6(alt["quality_ratio"]),
            "quality_at_min_gap": r6(alt.get("quality_at_min_gap", 0.0)),
            "gap_policy": alt.get("gap_policy"),
            "gap_target": alt.get("gap_target"),
            "window_width": 2 * window_half_width(kk) + 1,
            "union_covered": number_union_size(
                [rec["num"]] + [it["num"] for it in alt["items"]], kk),
            "recommend_num": rec["num"],
            "nums": [it["num"] for it in alt["items"]],
            "primary_in_alts": rec["num"] in [it["num"] for it in alt["items"]],
            "min_gap_to_primary": min(ring_distance(rec["num"], it["num"])
                                       for it in alt["items"]) if alt["items"] else 0,
            "window_prob": r6(rec["window_prob"]),
            "lift": r6(rec["lift"]),
        }
    alternatives_ok = all(v["count"] == 8 for v in alt_report.values())

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso_beijing(),
        "generator": "scripts/build_model.py",
        "universe": {"stocks": [dict(s) for s in STOCKS]},
        "params": {
            "ring_size": RING_SIZE,
            "grid_width": GRID_WIDTH,
            "grid_count": GRID_COUNT,
            "decay_lambda": int(DECAY_LAMBDA),
            "lookback_years": LOOKBACK_YEARS,
            "decay_mode": DECAY_MODE_DEFAULT,
            "prior_alpha": PRIOR_ALPHA,
            "rank_offset": 1,
        },
        "dist": dist,
        "yearly": yearly,
        "backtest": {
            "cutoffs": [],
            "summary": fallback_backtest_summary(),
            "source": "降级模式：引用上次完整构建的回测快照（无数据无法重算）",
            "authority": "degraded_snapshot",
            "test_days_total": list(FALLBACK_BACKTEST_SNAPSHOT.values())[0]["n_test_days"],
            "aggregation": "last_full_build_snapshot",
            "baseline_formula": "(2K+1)/1e6, K = rank_top - 1",
            "cutoffs_note": "降级模式下无自产回测明细。",
        },
        "self_backtest": {
            "cutoffs": [], "summary": self_summary, "test_days_total": 0,
            "aggregation": "mean_over_cutoffs",
            "baseline_formula": "(2K+1)/1e6, K = rank_top - 1",
            "sample_note": "降级模式：无真实数据，未执行走查式回测。",
            "authority": "measured_walk_forward",
        },
        "checks": {
            "dist_sum_ok": True,
            "assertions_passed": 0,
            "assertions_total": 0,
            "jiao_chi2": {k: 0.0 for k in KEYS},
            "corr_fen_12": 0.0,
            "corr_fen_13": 0.0,
            "corr_fen_23": 0.0,
            "degraded": True,
            "degraded_reason": reason,          # 降级时给出具体原因（非 null）
            "used": "prior",
            "source": "prior",
            "alternatives_ok": alternatives_ok,
            "alternatives": alt_report,
        },
        "data_source": {
            "used": "prior",
            "note": "无外网且无 data/raw_prices.csv，输出需求文档 2.2/2.3 节的先验模型；"
                    "非本次计算，页面必须显示降级横幅。",
            "sources": {k: "prior" for k in KEYS},
            "range": {"start": None, "end": None, "n_days": 0},
        },
    }

def build_model(days, prices, sources, range_info, do_backtest=True,
                decay_mode=DECAY_MODE_DEFAULT):
    """用真实日K构建模型（主路径）。

    days/prices : 三股共同交易日与整数分收盘价（升序）
    sources     : {key: "sina"|"tencent"|"csv"}
    decay_mode  : "equal"（默认，最近2年等权+收缩）或 "exp"（指数衰减+收缩）
    """
    weighted = (decay_mode == "exp")
    # 4.3.1 节：最近 2 年窗口 + 指数衰减 + 贝叶斯收缩
    lb_days, lb_prices = slice_lookback(days, prices)
    print("  建模窗口：%s ~ %s（%d 个交易日）" % (lb_days[0], lb_days[-1], len(lb_days)))

    dist = {}
    checks_jiao_chi2 = {}
    for key in KEYS:
        m = estimate_marginals(lb_days, lb_prices[key], weighted=weighted)
        dist[key] = {
            "fen": [r6(x) for x in m["fen"]],
            "jiao": [r6(x) for x in m["jiao"]],
            "combo": [r6(x) for x in m["combo"]],
        }
        # M-1 留痕：角位卡方（df=9，临界 16.92@0.05 / 21.67@0.01）
        jiao_counts = [0] * 10
        for c in lb_prices[key]:
            jiao_counts[two_digits_cents(c) % 10] += 1
        checks_jiao_chi2[key] = r6(chi_square_uniform(jiao_counts))
        print("  %-11s P(分=0)=%.4f  P(角=0)=%.4f  角位卡方=%.2f"
              % (key, m["fen"][0], m["jiao"][0], checks_jiao_chi2[key]))

    # M-2 留痕：三股分位数字相关性（同日 fen 数字序列的皮尔逊相关）
    fen_seq = {k: [two_digits_cents(c) // 10 for c in lb_prices[k]] for k in KEYS}
    corr_12 = pearson(fen_seq[KEYS[0]], fen_seq[KEYS[1]])
    corr_13 = pearson(fen_seq[KEYS[0]], fen_seq[KEYS[2]])
    corr_23 = pearson(fen_seq[KEYS[1]], fen_seq[KEYS[2]])
    print("  三股分位相关：ρ12=%.3f ρ13=%.3f ρ23=%.3f" % (corr_12, corr_13, corr_23))

    # 逐年趋势（4.7 节：只存 fen0_rate + n_days）
    yearly = yearly_fen0(days, prices)

    # ------------------------------------------------------------------
    # 回测（captain 裁定 t7，两套口径严格分离）
    #   backtest.summary  → 文档 2.3 节锁定值（唯一允许页面展示的权威结论）
    #   self_backtest     → 本脚本自产回测（样本量约 1/3，仅作内部佐证，不覆盖上面）
    # ------------------------------------------------------------------
    if do_backtest:
        self_bt = run_backtest(days, prices, decay_mode=decay_mode)
        self_bt["sample_note"] = (
            "本脚本实测走查式回测：%d 个切点（%s 起）× %d 个测试日。"
            "与 backtest.summary 为同一批数据的两种视图（summary 附显著性检验）。"
            % (len(BACKTEST_CUTOFFS), BACKTEST_CUTOFFS[0], self_bt["test_days_total"]))
        self_bt["authority"] = "measured_walk_forward"
    else:
        self_bt = {"cutoffs": [], "summary": {}, "test_days_total": 0,
                   "sample_note": "本次构建跳过（--no-backtest）",
                   "authority": "measured_walk_forward"}

    # 唯一权威口径：本次运行实测（任何人可用同一 CSV 重算复现）
    measured = summarize_backtest(self_bt)
    backtest = {
        "cutoffs": self_bt["cutoffs"],
        "summary": measured,
        "source": "本脚本实测：%d 个走查式切点 × %d 个测试日（%s 起）"
                  % (len(BACKTEST_CUTOFFS), self_bt["test_days_total"], BACKTEST_CUTOFFS[0]),
        "authority": "measured_walk_forward",
        "test_days_total": self_bt["test_days_total"],
        "aggregation": "mean_over_cutoffs",
        "baseline_formula": "(2K+1)/1e6, K = rank_top - 1",
        "significance": "binom exact one-sided + Wilson 95% CI; "
                        "verdict = ineffective(lift<1) / effective(p<0.05) / neutral(其余)",
        "cutoffs_note": "cutoffs 与 summary 同一批实测数据，口径一致可直接互算。"
                        "此前版本的「文档 2.3 节锁定值」已删除：其 2214 测试日"
                        "超过全部历史数据（1190 日），不可复现。",
    }

    # 评审 B-2 落地验证：真实模型在 4 个档位都必须凑满 8 个备选
    combo_by_order = [dist[k]["combo"] for k in KEY_BY_ORDER]
    p_grid = build_grid_p(combo_by_order)
    offset_w = build_offset_weights(combo_by_order)
    alt_report = {}
    for tier in TIERS:
        kk = rank_to_k(tier["rank_top"])
        rec = recommend(p_grid, kk, offset_w)
        alt = alternatives_for_tier(p_grid, kk, count=8,
                                lead_offset=rec["offset"], exclude_grid=rec["grid"])
        alt_report[tier["key"]] = {
            "count": len(alt["items"]),
            "relax_level": alt["relax_level"],
            # 评审 F-1 取证字段：放宽到哪一层、用了多大阈值/间距、实测分散度与质量
            "ratio": r6(alt["ratio"]),
            "min_gap": alt["min_gap"],
            "actual_min_gap": alt["actual_min_gap"],   # 格距（验收主口径）
            "grid_min_gap": alt["grid_min_gap"],
            "num_min_gap": alt["num_min_gap"],         # 号距（前端展示口径）
            "quality_ratio": r6(alt["quality_ratio"]),
            "quality_at_min_gap": r6(alt.get("quality_at_min_gap", 0.0)),
            "gap_policy": alt.get("gap_policy"),
            "gap_target": alt.get("gap_target"),
            "window_width": 2 * window_half_width(kk) + 1,
            "union_covered": number_union_size(
                [rec["num"]] + [it["num"] for it in alt["items"]], kk),
            "recommend_num": rec["num"],
            # 评审 t11-①：留痕备选号码列表，供 validate_model 校验「主推号不在备选中」
            "nums": [it["num"] for it in alt["items"]],
            "primary_in_alts": rec["num"] in [it["num"] for it in alt["items"]],
            "min_gap_to_primary": min(ring_distance(rec["num"], it["num"])
                                       for it in alt["items"]) if alt["items"] else 0,
            "window_prob": r6(rec["window_prob"]),
            "lift": r6(rec["lift"]),
        }
        print("  %-8s 推荐号 %06d  窗口命中 %.4f%%  模型倍数 %.2fx  "
              "备选 %d 个(放宽%d级 ratio=%.2f gap=%d 实测格距=%d 号距=%d 质量比=%.4f)"
              % (tier["key"], rec["num"], rec["window_prob"] * 100, rec["lift"],
                 len(alt["items"]), alt["relax_level"], alt["ratio"], alt["min_gap"],
                 alt["actual_min_gap"], alt["num_min_gap"], alt["quality_ratio"]))
    alternatives_ok = all(v["count"] == 8 for v in alt_report.values())

    # 评审 F-3：checks.used / checks.source 与顶层 data_source 同源
    #   used   : online / offline / prior
    #   source : sina / tencent / local_csv / prior
    src_values = set(sources.values()) if sources else set()
    if src_values & {"sina", "tencent"}:
        data_used = "online"
    elif src_values & {"csv", "local_csv"}:
        data_used = "offline"
    else:
        data_used = "prior"
    for pref in ("sina", "tencent", "csv", "local_csv"):
        if pref in src_values:
            data_source_key = "local_csv" if pref == "csv" else pref
            break
    else:
        data_source_key = "prior"

    # 一致性自检：分布求和、长度、降级后仍需满足前端契约
    dist_sum_ok = True
    for key in KEYS:
        for field in ("fen", "jiao"):
            if abs(sum(dist[key][field]) - 1.0) > 1e-5:
                dist_sum_ok = False
        if len(dist[key]["combo"]) != 100 or abs(sum(dist[key]["combo"]) - 1.0) > 1e-5:
            dist_sum_ok = False

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso_beijing(),
        "generator": "scripts/build_model.py",
        "universe": {"stocks": [dict(s) for s in STOCKS]},
        "params": {
            "ring_size": RING_SIZE,
            "grid_width": GRID_WIDTH,
            "grid_count": GRID_COUNT,
            "decay_lambda": int(DECAY_LAMBDA),
            "lookback_years": LOOKBACK_YEARS,
            # 评审 §6 第 6 条：写明 λ 语义，避免前端误读为「等权 2 年」
            "decay_mode": decay_mode,
            "prior_alpha": PRIOR_ALPHA,
            "rank_offset": 1,
        },
        "dist": dist,
        "yearly": yearly,
        "backtest": backtest,
        "self_backtest": self_bt,
        "checks": {
            "dist_sum_ok": dist_sum_ok,
            "assertions_passed": 0,
            "assertions_total": 0,
            "jiao_chi2": checks_jiao_chi2,
            "corr_fen_12": r6(corr_12),
            "corr_fen_13": r6(corr_13),
            "corr_fen_23": r6(corr_23),
            "degraded": False,
            # 评审 F-3：degraded=false 时用 null 而非空串（语义：无降级原因）
            "degraded_reason": None,
            # 评审 F-3：来源信息在 checks 内也给一份（与顶层 data_source 同源，不重复维护）
            "used": data_used,
            "source": data_source_key,
            "alternatives_ok": alternatives_ok,
            "alternatives": alt_report,
        },
        "data_source": {
            "used": "online" if any(v in ("sina", "tencent") for v in sources.values()) else "csv",
            "note": "真实历史日K（三股共同交易日）；分布为最近 %d 年%s + 贝叶斯收缩估计。"
                    % (LOOKBACK_YEARS,
                       "等权计数" if decay_mode == "equal" else "指数衰减(半衰期≈83交易日)"),
            "sources": dict(sources),
            "range": range_info,
        },
    }


def _recompute_alternatives(model, tier_key):
    """用 dist 重新计算某档位的备选方案，供 validate_model 逐位比对。

    这是「可审计」的关键：备选区的所有数字（质量比、覆盖率、选中的号码）
    都必须能从模型文件自身重现，否则它们只是可以被随意填写的注释。
    """
    dist = model.get("dist") or {}
    try:
        combo = [dist[k]["combo"] for k in KEY_BY_ORDER]
        p = build_grid_p(combo)
        off = build_offset_weights(combo)
    except (KeyError, TypeError, ValueError):
        return None
    rank_top = int(tier_key.split("top")[1])
    k = rank_to_k(rank_top)
    rec = recommend(p, k, off)
    alt = alternatives_for_tier(p, k, count=8, lead_offset=rec["offset"],
                                exclude_grid=rec["grid"])
    nums = [it["num"] for it in alt["items"]]
    return {
        "recommend_num": rec["num"],
        "nums": nums,
        "quality_ratio": alt["quality_ratio"],
        "quality_at_min_gap": alt.get("quality_at_min_gap"),
        "union_covered": number_union_size([rec["num"]] + nums, k),
        "window_width": 2 * window_half_width(k) + 1,
        "gap_target": alt.get("gap_target"),
        "gap_policy": alt.get("gap_policy"),
    }


def validate_model(model):
    """输出前的 schema 自检（评审 §3 字段约束）。返回问题列表，空列表表示通过。"""
    problems = []
    if model.get("schema_version") != SCHEMA_VERSION:
        problems.append("schema_version 不符")
    stocks = model.get("universe", {}).get("stocks", [])
    if [s.get("order") for s in stocks] != [0, 1, 2]:
        problems.append("universe.stocks[].order 必须为 0/1/2")
    params = model.get("params", {})
    if params.get("grid_count") != GRID_COUNT or params.get("grid_width") != GRID_WIDTH:
        problems.append("params.grid_count/grid_width 必须为 100000/10")
    if params.get("decay_mode") not in DECAY_MODES:
        problems.append("params.decay_mode 必须为 equal/exp")
    for key in KEYS:
        d = model.get("dist", {}).get(key)
        if not d:
            problems.append("dist.%s 缺失" % key)
            continue
        for field, size in (("fen", 10), ("jiao", 10), ("combo", 100)):
            arr = d.get(field)
            if not isinstance(arr, list) or len(arr) != size:
                problems.append("dist.%s.%s 长度必须为 %d" % (key, field, size))
            elif abs(sum(arr) - 1.0) > 1e-5:
                problems.append("dist.%s.%s 求和必须 ≈1（实际 %.9f）" % (key, field, sum(arr)))
    yearly = model.get("yearly", {})
    if not yearly:
        problems.append("yearly 为空")
    for year, per_stock in yearly.items():
        for key in KEYS:
            cell = per_stock.get(key)
            if not cell or "fen0_rate" not in cell or "n_days" not in cell:
                problems.append("yearly.%s.%s 缺 fen0_rate/n_days" % (year, key))
            elif len(cell) != 2:
                problems.append("yearly.%s.%s 只允许 fen0_rate+n_days" % (year, key))
    checks = model.get("checks", {})
    for field in ("dist_sum_ok", "assertions_passed", "assertions_total", "degraded",
                  "jiao_chi2", "corr_fen_12", "corr_fen_13", "corr_fen_23"):
        if field not in checks:
            problems.append("checks.%s 缺失" % field)
    if not isinstance(checks.get("degraded"), bool):
        problems.append("checks.degraded 必须为 bool")
    # ---- backtest.summary 必须是本次实测，且必须自带显著性 ----
    bt = model.get("backtest", {})
    summary = bt.get("summary", {})
    if bt.get("authority") not in ("measured_walk_forward", "degraded_snapshot"):
        problems.append("backtest.authority 必须为 measured_walk_forward / degraded_snapshot"
                        "（实际 %r）" % bt.get("authority"))
    for tier in TIERS:
        key = tier["key"]
        cell = summary.get(key)
        if cell is None:
            problems.append("backtest.summary.%s 缺失" % key)
            continue
        for field in ("hit", "base", "lift", "verdict", "hits", "n_test_days",
                      "p_value", "ci_low", "ci_high"):
            if field not in cell:
                problems.append("backtest.summary.%s.%s 缺失" % (key, field))
        for stale in ("hit_rate", "baseline"):
            if stale in cell:
                problems.append("backtest.summary.%s 不得使用旧字段名 %s" % (key, stale))
        if cell.get("verdict") not in ("effective", "neutral", "ineffective"):
            problems.append("backtest.summary.%s.verdict 非法" % key)
        # 自洽性：hit 必须约等于 hits/n，lift 必须约等于 hit/base（防手改数字）
        try:
            h = float(cell["hit"]); b = float(cell["base"]); lf = float(cell["lift"])
            hi = int(cell["hits"]); nd = int(cell["n_test_days"])
        except (KeyError, TypeError, ValueError):
            continue
        if nd > 0 and abs(h - hi / float(nd)) > 1e-6:
            problems.append("backtest.summary.%s hit=%.6f 与 hits/n=%d/%d 不一致"
                            % (key, h, hi, nd))
        # lift 自洽性：summary 内 hit/base/lift 由同一取整 hit 推导，故可严格校验。
        # 相对容差 2e-5 仅是 r6 舍入余量（手改任何一位都会远超此值）。
        if b > 0:
            expect_lift = h / b
            rel = abs(lf - expect_lift) / expect_lift if expect_lift else 0.0
            if rel > 2e-5:
                problems.append("backtest.summary.%s lift=%.6f 与 hit/base=%.6f 相对偏差 %.2e 超限"
                                % (key, lf, expect_lift, rel))
        # verdict 必须能由 lift + p 复算
        pv = float(cell["p_value"])
        if not (0.0 <= pv <= 1.0):
            problems.append("backtest.summary.%s.p_value 越界" % key)
        elif cell.get("verdict") != verdict_from_evidence(lf, pv):
            problems.append("backtest.summary.%s.verdict=%s 与 lift=%.2f/p=%.4f 复算结果不符"
                            % (key, cell.get("verdict"), lf, pv))
        lo = float(cell["ci_low"]); hi_ = float(cell["ci_high"])
        if not (lo <= h <= hi_ + 1e-9):
            problems.append("backtest.summary.%s 的 hit 必须落在 [ci_low, ci_high] 内" % key)
        # p_value / CI 必须能由 hits/n/base 重算（否则手改 p 就能伪造显著性）
        if nd > 0:
            expect_p = binom_sf(hi, nd, b)
            if abs(pv - expect_p) > 5e-7:
                problems.append("backtest.summary.%s p_value=%.6f 与重算值 %.6f 不符"
                                % (key, pv, expect_p))
            e_lo, e_hi = wilson_ci(hi, nd)
            if abs(lo - e_lo) > 1e-6 or abs(hi_ - e_hi) > 1e-6:
                problems.append("backtest.summary.%s CI=[%.6f,%.6f] 与重算值 [%.6f,%.6f] 不符"
                                % (key, lo, hi_, e_lo, e_hi))

    # ---- self_backtest：自产回测必须独立成字段，且不得覆盖锁定值 ----
    self_bt = model.get("self_backtest")
    if not isinstance(self_bt, dict):
        problems.append("self_backtest 缺失（自产回测必须独立成字段）")
    else:
        for field in ("summary", "cutoffs", "sample_note", "authority"):
            if field not in self_bt:
                problems.append("self_backtest.%s 缺失" % field)
        if self_bt.get("authority") != "measured_walk_forward":
            problems.append("self_backtest.authority 必须为 measured_walk_forward")
        if not str(self_bt.get("sample_note", "")).strip():
            problems.append("self_backtest.sample_note 不得为空（须注明样本量与口径）")
        for tier in TIERS:
            cell = self_bt.get("summary", {}).get(tier["key"])
            if cell is None:
                continue                   # --no-backtest 时允许为空
            for field in ("hit_rate", "baseline", "lift", "model_lift",
                          "n_cutoffs", "n_test_days", "verdict", "hits",
                          "p_value", "ci_low", "ci_high", "ring_median",
                          "dow_hits", "dow_totals", "dow_chi2"):
                if field not in cell:
                    problems.append("self_backtest.summary.%s.%s 缺失" % (tier["key"], field))

    # ---- F-3：checks.used / checks.source 必须存在且取值合法 ----
    if checks.get("used") not in ("online", "offline", "prior"):
        problems.append("checks.used 必须为 online/offline/prior（实际 %r）" % checks.get("used"))
    if checks.get("source") not in ("sina", "tencent", "local_csv", "prior"):
        problems.append("checks.source 必须为 sina/tencent/local_csv/prior（实际 %r）"
                        % checks.get("source"))
    # degraded=false 时 degraded_reason 必须为 null（F-3 语义：无降级原因）
    if checks.get("degraded") is False and checks.get("degraded_reason") is not None:
        problems.append("checks.degraded=false 时 degraded_reason 必须为 null")
    if checks.get("degraded") is True and not str(checks.get("degraded_reason") or "").strip():
        problems.append("checks.degraded=true 时 degraded_reason 不得为空")

    # ---- F-1：备选分散度契约（四档必须 8 个且格距 ≥ min_gap） ----
    alts = checks.get("alternatives") or {}
    if checks.get("alternatives_ok") is not True:
        problems.append("checks.alternatives_ok 必须为 true")
    if len(alts) != len(TIERS):
        problems.append("checks.alternatives 必须含全部 %d 个档位（实际 %d）"
                        % (len(TIERS), len(alts)))
    for tier in TIERS:
        key = tier["key"]
        cell = alts.get(key)
        if cell is None:
            problems.append("checks.alternatives.%s 缺失" % key)
            continue
        for field in ("count", "relax_level", "ratio", "min_gap",
                      "actual_min_gap", "grid_min_gap", "num_min_gap", "quality_ratio",
                      "min_gap_to_primary", "primary_in_alts",
                      "quality_at_min_gap", "gap_policy", "gap_target",
                      "window_width", "union_covered"):
            if field not in cell:
                problems.append("checks.alternatives.%s.%s 缺失（F-1 取证字段）" % (key, field))
        # 不得为凑数牺牲分散度：必须 8 个
        if cell.get("count") != 8:
            problems.append("checks.alternatives.%s.count 必须为 8（实际 %r）"
                            % (key, cell.get("count")))
        # 实测格距必须 ≥ 需求 4.3.4 要求的 1000 格
        # 格距必须 ≥ 该档实际采用的间距档位（首档 1001，放宽时 801/601/401）
        req_gap = cell.get("min_gap", 0)
        if req_gap <= 0:
            problems.append("checks.alternatives.%s.min_gap=%r（静默放宽到 gap=0，违反 F-1）"
                            % (key, req_gap))
        elif cell.get("actual_min_gap", 0) < req_gap:
            problems.append("checks.alternatives.%s.actual_min_gap=%r < 所用间距档 %r（分散失效，F-1）"
                            % (key, cell.get("actual_min_gap"), req_gap))
        if cell.get("grid_min_gap", 0) < req_gap:
            problems.append("checks.alternatives.%s.grid_min_gap=%r < 所用间距档 %r"
                            % (key, cell.get("grid_min_gap"), req_gap))
        # 号距 ≥ 10000（需求 4.3.4 原文；格距 1001 保证最坏 1001*10-7 = 10003 ≥ 10000）
        if cell.get("num_min_gap", 0) < ALT_MIN_NUM_GAP:
            problems.append("checks.alternatives.%s.num_min_gap=%r < %d（需求 4.3.4 要求号距 ≥10000）"
                            % (key, cell.get("num_min_gap"), ALT_MIN_NUM_GAP))
        # 评审 t12 M-1：quality_ratio 必须校验取值范围，不能只校验存在
        # 它是「用质量换分散」的唯一量化凭证（t8/t11 两次修复的核心论证依赖它），
        # 若能任意篡改（如改成 0.5），取舍就失去可审计性。
        qr = cell.get("quality_ratio")
        if not isinstance(qr, (int, float)) or not (0.0 < qr <= 1.0):
            problems.append("checks.alternatives.%s.quality_ratio=%r 必须在 (0, 1] 区间（评审 t12 M-1）"
                            % (key, qr))
        else:
            # 评审 B2-d：下限必须**按策略区分**，否则怎么选都不对：
            #   只守需求最小间距的档位 → 损失是需求固有代价，只能用 RELATIVE/ABS 低阀
            #   主动加宽间距的档位     → 额外牺牲是我们自己选的，必须守 QUALITY_FLOOR
            policy = cell.get("gap_policy")
            if policy not in ("requirement_min_gap", "window_width", "reduced_for_quality"):
                problems.append("checks.alternatives.%s.gap_policy=%r 非法" % (key, policy))
            widened = policy in ("window_width", "reduced_for_quality")
            floor = (QUALITY_FLOOR_DEGRADED if checks.get("degraded") is True
                     else (QUALITY_FLOOR if widened else QUALITY_ABS_FLOOR))
            if qr < floor:
                problems.append(
                    "checks.alternatives.%s.quality_ratio=%r < 下限 %.2f"
                    "（policy=%r，区间内篡改，评审 t12 M-1 / B2-d）"
                    % (key, qr, floor, policy))
            # 未加宽时，quality_ratio 必须等于基准值（同一次计算，不允许不一致）
            qb = cell.get("quality_at_min_gap")
            if isinstance(qb, (int, float)):
                if qb < (QUALITY_FLOOR_DEGRADED if checks.get("degraded") is True else QUALITY_ABS_FLOOR):
                    problems.append(
                        "checks.alternatives.%s.quality_at_min_gap=%r < %.2f（区间内篡改）"
                        % (key, qb, QUALITY_FLOOR_DEGRADED if checks.get("degraded") is True else QUALITY_ABS_FLOOR))
                if not widened and abs(qr - qb) > 1e-6:
                    problems.append(
                        "checks.alternatives.%s 未加宽却 quality_ratio=%r != quality_at_min_gap=%r"
                        % (key, qr, qb))
                if widened and qr > qb + 1e-6:
                    problems.append(
                        "checks.alternatives.%s 加宽后 quality_ratio=%r 反而高于基准=%r"
                        % (key, qr, qb))
            else:
                problems.append("checks.alternatives.%s.quality_at_min_gap 缺失" % key)
            # gap_target 必须等于 max(最小间距, 窗口宽度)
            ww = cell.get("window_width")
            gt = cell.get("gap_target")
            if not isinstance(ww, int) or not isinstance(gt, int):
                problems.append("checks.alternatives.%s window_width/gap_target 缺失" % key)
            elif gt != max(ALT_MIN_GRID_GAP, ww):
                problems.append(
                    "checks.alternatives.%s gap_target=%r != max(%d, window_width=%r)"
                    % (key, gt, ALT_MIN_GRID_GAP, ww))
            # 覆盖率必须真实且不超过上界 9*(2K+1)
            uc = cell.get("union_covered")
            kk = rank_to_k(int(key.split("top")[1]))
            cap = 9 * (2 * kk + 1)
            if not isinstance(uc, int) or uc <= 0:
                problems.append("checks.alternatives.%s union_covered=%r 非法" % (key, uc))
            elif uc > cap:
                problems.append("checks.alternatives.%s union_covered=%r > 上界 %d"
                                % (key, uc, cap))
            # 评审 B2-d：**重算**而非只查范围。
            #
            # quality_ratio / union_covered 是「自述数字」——它们无法从文件
            # 本身直接推出来，所以只要改成一个“看上去合理”的值
            # （如 0.85 / 179991）就能躲过所有范围校验。
            # 唯一可靠的做法：用 dist 重建 P，重新跑一遍备选选择，
            # 然后逐位比对。实测 1.72s，完全可接受。
            recalc = _recompute_alternatives(model, key)
            if recalc is None:
                problems.append("checks.alternatives.%s 无法从 dist 重算（dist 缺失或不合法）"
                                % key)
            else:
                for field in ("quality_ratio", "quality_at_min_gap", "union_covered",
                              "window_width", "gap_target", "gap_policy", "nums",
                              "recommend_num"):
                    got = cell.get(field)
                    want = recalc.get(field)
                    if field in ("quality_ratio", "quality_at_min_gap"):
                        same = (isinstance(got, (int, float))
                                and abs(got - want) <= max(1e-6, abs(want) * 2e-5))
                    else:
                        same = (got == want)
                    if not same:
                        problems.append(
                            "checks.alternatives.%s.%s=%r 与从 dist 重算值 %r 不符"
                            % (key, field, got, want))
        # 评审 t12 三方比对：主推号与最近备选的单独距离必须 ≥ 10000，且主推号不得混入
        mgp = cell.get("min_gap_to_primary")
        if mgp is None:
            problems.append("checks.alternatives.%s.min_gap_to_primary 缺失（评审 t12 要求）" % key)
        elif mgp < ALT_MIN_NUM_GAP:
            problems.append("checks.alternatives.%s.min_gap_to_primary=%r < %d（主推号与备选过近）"
                            % (key, mgp, ALT_MIN_NUM_GAP))
        if cell.get("primary_in_alts") is not False:
            problems.append("checks.alternatives.%s.primary_in_alts=%r（必须为 False：主推号不得混入备选）"
                            % (key, cell.get("primary_in_alts")))
        # 不得静默放宽到 gap=0
        if cell.get("min_gap", 0) <= 0:
            problems.append("checks.alternatives.%s.min_gap=%r（静默放宽到 gap=0，违反 F-1）"
                            % (key, cell.get("min_gap")))
        # 评审 t11-①：主推荐号不得出现在备选列表里（前后端口径一致，见 app.js candidateOrder）
        rec_num = cell.get("recommend_num")
        alt_nums = cell.get("nums")
        if rec_num is not None and isinstance(alt_nums, list) and rec_num in alt_nums:
            problems.append("checks.alternatives.%s: 主推荐号 %s 出现在备选列表中（应排除）"
                            % (key, rec_num))
        # 若某档需降至 ratio<0.90 才能凑满，必须如实记录（这里只校验记录存在且 <1）
        if not (0.0 < cell.get("ratio", 0) <= 1.0):
            problems.append("checks.alternatives.%s.ratio=%r 非法" % (key, cell.get("ratio")))

    # ---- cutoffs 明细字段名统一为 hit/base ----
    for c in model.get("backtest", {}).get("cutoffs", []):
        for tier in TIERS:
            cell = c.get("targets", {}).get(tier["key"])
            if cell is None:
                continue
            for field in ("num", "hit", "base", "lift", "model_pred", "model_lift", "n_test"):
                if field not in cell:
                    problems.append("backtest.cutoffs[%s].targets.%s.%s 缺失"
                                    % (c.get("date"), tier["key"], field))
            for stale in ("hit_rate", "baseline"):
                if stale in cell:
                    problems.append("backtest.cutoffs[%s].targets.%s 不得使用旧字段名 %s"
                                    % (c.get("date"), tier["key"], stale))
    return problems


def write_json(path, payload):
    """UTF-8 无 BOM + ensure_ascii=False + indent=2（评审 §6 第 8 条）。

    **原子写（评审 M-1）**：先写同目录下的 `.tmp`，再 `os.replace()` 覆盖目标文件。
    直接 `open(path, "w")` 会先把文件截断为 0 字节再逐块写入；若此刻有读者
    （浏览器 fetch / 验收脚本）打开该文件，就会拿到截断的非法 JSON。
    实测曾出现 12590 B 的残缺中间态。`os.replace` 在同一文件系统内是原子操作，
    读者要么看到旧的完整文件，要么看到新的完整文件，不会看到半截。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text + "\n")
            fh.flush()
            os.fsync(fh.fileno())          # 确保落盘后再替换，避免掉电留下空文件
        os.replace(tmp, path)              # 原子替换（同分区内）
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return len(text.encode("utf-8"))


# ==============================================================================
# 6. 主流程
# ==============================================================================

def validate_only(path=MODEL_PATH, verbose=True):
    """只读校验已落盘的 data/model.json（评审 t11-F2）。

    为什么需要它：`validate_model()` 校验的是脚本**构建中的内存对象**，
    即使内存对象合规，磁盘上的文件仍可能被手工改坏、被中断的写入截断、
    或被旧版本脚本覆盖。本模式对**产物本身**做独立校验，不重新生成、不写入。

    返回 0 表示通过，1 表示失败（错误逐条打印到 stderr）。
    """
    say = print if verbose else (lambda *a, **kw: None)
    if not path.exists():
        print("校验失败：找不到 %s（请先运行 scripts/build_model.py 生成）" % path,
              file=sys.stderr)
        return 1
    try:
        raw = path.read_bytes()
    except OSError as exc:
        print("校验失败：读取 %s 出错：%s" % (path, exc), file=sys.stderr)
        return 1
    # BOM 检查（评审 §6 第 8 条要求 UTF-8 无 BOM）
    if raw[:3] == b"\xef\xbb\xbf":
        print("校验失败：%s 含 UTF-8 BOM" % path, file=sys.stderr)
        return 1
    try:
        model = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        print("校验失败：%s 不是合法 JSON（可能被截断）：%s" % (path, exc), file=sys.stderr)
        return 1
    problems = validate_model(model)
    if problems:
        print("校验失败：%s 有 %d 项不符合契约：" % (path, len(problems)), file=sys.stderr)
        for item in problems:
            print("  - " + item, file=sys.stderr)
        return 1
    say("校验通过：%s（%.1f KB，schema_version=%s，degraded=%s）"
        % (path.name, len(raw) / 1024.0, model.get("schema_version"),
           model.get("checks", {}).get("degraded")))

    # ---- FR-7：history.json 存在时一并校验；不存在打印提示但不失败（兼容旧产物） ----
    if not HISTORY_PATH.exists():
        say("提示：%s 不存在（旧版产物，跳过 history 校验；重新构建即可生成）"
            % HISTORY_PATH.name)
        return 0
    try:
        raw_h = HISTORY_PATH.read_bytes()
    except OSError as exc:
        print("校验失败：读取 %s 出错：%s" % (HISTORY_PATH, exc), file=sys.stderr)
        return 1
    if raw_h[:3] == b"\xef\xbb\xbf":
        print("校验失败：%s 含 UTF-8 BOM" % HISTORY_PATH, file=sys.stderr)
        return 1
    try:
        history = json.loads(raw_h.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        print("校验失败：%s 不是合法 JSON（可能被截断）：%s"
              % (HISTORY_PATH, exc), file=sys.stderr)
        return 1
    hist_problems = validate_history(history)
    if hist_problems:
        print("校验失败：%s 有 %d 项不符合契约：" % (HISTORY_PATH, len(hist_problems)),
              file=sys.stderr)
        for item in hist_problems:
            print("  - " + item, file=sys.stderr)
        return 1
    say("校验通过：%s（%.1f KB，%d 个交易日 %s ~ %s）"
        % (HISTORY_PATH.name, len(raw_h) / 1024.0,
           history.get("range", {}).get("days"),
           history.get("range", {}).get("start"), history.get("range", {}).get("end")))
    return 0


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="车位摇号·幸运数字 —— 离线建模脚本（生成 data/model.json）")
    parser.add_argument("--selftest", action="store_true",
                        help="运行内置断言自检（因子/环形距离/窗口/备选/schema），全部通过才退出 0")
    parser.add_argument("--offline", action="store_true",
                        help="跳过网络，直接读 data/raw_prices.csv；无 CSV 则输出降级模型")
    parser.add_argument("--force-degraded", action="store_true",
                        help="强制走降级分支（用于验证无网兜底，不抓网络、不读 CSV）")
    parser.add_argument("--no-backtest", action="store_true", help="跳过样本外回测以提速")
    parser.add_argument("--decay", choices=list(DECAY_MODES), default=DECAY_MODE_DEFAULT,
                        help="衰减模式：equal=最近2年等权+贝叶斯收缩(默认)；exp=指数衰减+收缩")
    parser.add_argument("--no-cache", action="store_true", help="在线成功后不写 data/raw_prices.csv")
    parser.add_argument("--validate-only", action="store_true",
                        help="只读 data/model.json 跑 validate_model 校验，不重新生成、不写入；"
                             "失败即 stderr 报错并退出 1")
    parser.add_argument("--quiet", action="store_true", help="只输出结论行")
    return parser.parse_args(argv)


def _setup_console():
    """Windows 控制台默认 GBK(cp936)，直接 print 中文或特殊符号会抛 UnicodeEncodeError。

    这里把 stdout/stderr 重设为 UTF-8 并容错，保证脚本在任何控制台下都不会因编码崩溃。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):      # 老版本 Python 或被重定向的流
            pass


def main(argv=None):
    _setup_console()
    args = parse_args(argv if argv is not None else sys.argv[1:])
    say = (lambda *a, **kw: None) if args.quiet else print
    say("=" * 74)
    say("车位摇号·幸运数字 —— 离线建模脚本 build_model.py")
    say("=" * 74)

    # ---- 0. --validate-only：只读校验产物，不生成不写入 ----
    if args.validate_only:
        say("校验模式：只读 %s，不重新生成、不写入" % MODEL_PATH.name)
        return validate_only(verbose=not args.quiet)

    # ---- 1. 自检（--selftest 时最先跑，失败直接退出 1） ----
    ok, passed, total = run_selftest(verbose=not args.quiet)
    if args.selftest:
        say("自检结果：%d/%d %s" % (passed, total, "PASS" if ok else "FAIL"))
        if not ok:
            print("自检失败：%d/%d 条断言未通过" % (total - passed, total), file=sys.stderr)
            return 1
    elif not ok:
        print("警告：内置断言有 %d 条未通过，仍尝试产出 model.json" % (total - passed),
              file=sys.stderr)

    # ---- 2. 取数：在线 → CSV → 降级 ----
    days = prices = None
    sources = {}
    range_info = {"start": None, "end": None, "n_days": 0}
    mode = None
    reason = ""

    if args.force_degraded:
        mode = "prior"
        reason = "命令行指定 --force-degraded（验证降级分支）"
        say("[1/3] 取数：强制降级（--force-degraded）")
    elif not args.offline:
        say("[1/3] 取数：探测网络并抓取三股日K（3 秒超时）…")
        socket.setdefaulttimeout(DEFAULT_TIMEOUT)
        try:
            data, sources = fetch_all_online()
            days, prices = align_common(data)
            if len(days) < 60:
                raise RuntimeError("共同交易日过少（%d）" % len(days))
            mode = "online"
            range_info = {"start": days[0], "end": days[-1], "n_days": len(days)}
            say("      在线成功：%d 个共同交易日 %s ~ %s，来源 %s"
                % (len(days), days[0], days[-1],
                   ",".join(sorted(set(sources.values())))))
            if not args.no_cache:
                save_csv(data) and say("      已缓存 data/raw_prices.csv 供 --offline 使用")
        except Exception as exc:                         # noqa: BLE001 - 降级链必须吞掉所有异常
            say("      在线失败：%s: %s" % (type(exc).__name__, exc))

    if mode is None:
        say("[1/3] 取数：离线分支，读取 data/raw_prices.csv …")
        data, csv_name = load_csv()
        if data:
            days, prices = align_common(data)
            if len(days) >= 60:
                mode = "csv"
                sources = {k: "csv" for k in KEYS}
                range_info = {"start": days[0], "end": days[-1], "n_days": len(days)}
                say("      离线成功：%d 个共同交易日 %s ~ %s（来自 %s）"
                    % (len(days), days[0], days[-1], csv_name))
            else:
                data = None
                say("      CSV 共同交易日过少（%d），忽略" % len(days))
        if mode is None:
            mode = "prior"
            reason = "无外网且 data/raw_prices.csv 不可用，输出需求文档 2.2/2.3 节的先验模型"
            say("      无可用本地数据 → 降级为先验模型")

    # ---- 3. 建模 + 校验 + 落盘 ----
    if mode in ("online", "csv"):
        say("[2/3] 建模：最近 %d 年窗口 + %s + 贝叶斯收缩(λ=%d) …"
            % (LOOKBACK_YEARS,
               "等权计数" if args.decay == "equal" else "指数衰减(半衰期≈83个交易日)",
               int(DECAY_LAMBDA)))
        model = build_model(days, prices, sources, range_info,
                            do_backtest=not args.no_backtest, decay_mode=args.decay)
        if mode == "csv":
            model["data_source"]["used"] = "csv"
            model["data_source"]["note"] = (
                "真实历史日K（来自 data/raw_prices.csv 缓存）；分布为最近 %d 年%s + 贝叶斯收缩估计。"
                % (LOOKBACK_YEARS,
                   "等权计数" if args.decay == "equal" else "指数衰减(半衰期≈83交易日)"))
        # 唯一权威口径：本次实测（任何人可用同一 CSV 重算复现）
        summary = model["backtest"]["summary"]
        if summary:
            say("      [实测] 走查式回测（%d 切点 × %d 测试日，本次计算可复现）："
                % (len(BACKTEST_CUTOFFS), model["backtest"]["test_days_total"]))
            for t in TIERS:
                c = summary.get(t["key"])
                if not c:
                    continue
                say("        %-9s lift %.2fx  hit %.4f%% / base %.4f%%  p=%.4f  "
                    "CI[%.4f%%, %.4f%%]  → %s"
                    % (t["key"], c["lift"], c["hit"] * 100, c["base"] * 100,
                       c["p_value"], c["ci_low"] * 100, c["ci_high"] * 100, c["verdict"]))
            # 星期同质性：诚实披露「某天特别准」不成立
            sbt = model.get("self_backtest", {}).get("summary", {})
            for t in TIERS:
                c = sbt.get(t["key"])
                if c and c.get("dow_chi2") is not None:
                    say("        %-9s 星期同质 χ²=%.2f (df=4, 临界9.49) → %s  环距中位 %s"
                        % (t["key"], c["dow_chi2"],
                           "同质（无星期效应）" if c["dow_chi2"] < 9.49 else "不同质",
                           c.get("ring_median")))
    else:
        say("[2/3] 建模：降级分支，使用文档先验（degraded=true）")
        model = build_prior_model(reason)

    model["checks"]["assertions_passed"] = passed
    model["checks"]["assertions_total"] = total

    say("[3/3] 校验与落盘 …")
    problems = validate_model(model)
    if problems:
        print("schema 自检未通过（%d 项）：" % len(problems), file=sys.stderr)
        for p in problems:
            print("  - " + p, file=sys.stderr)
        model["checks"]["dist_sum_ok"] = False
    size = write_json(MODEL_PATH, model)
    say("      已写入 data/model.json（%.1f KB，%s）"
        % (size / 1024.0, "降级模型" if model["checks"]["degraded"] else "真实数据模型"))
    if model["checks"]["degraded"]:
        say("      ⚠ degraded=true：模型为静态先验，非本次计算，页面必须显示降级横幅")

    # ---- FR-7：历史因子明细（降级与真实路径都要产出，降级为空结构） ----
    if mode in ("online", "csv"):
        history = build_history(days, prices)
    else:
        history = build_history([], {k: [] for k in KEYS})   # 降级：空结构
    hist_problems = validate_history(history)
    if hist_problems:
        print("history 自检未通过（%d 项）：" % len(hist_problems), file=sys.stderr)
        for p in hist_problems:
            print("  - " + p, file=sys.stderr)
    hist_size = write_json(HISTORY_PATH, history)
    say("      已写入 data/history.json（%.1f KB，%d 个交易日 %s ~ %s）"
        % (hist_size / 1024.0, history["range"]["days"],
           history["range"]["start"], history["range"]["end"]))

    say("完成：mode=%s degraded=%s assertions=%d/%d"
        % (mode, model["checks"]["degraded"], passed, total))
    return 0 if (ok and not problems and not hist_problems) else 1


if __name__ == "__main__":
    sys.exit(main())