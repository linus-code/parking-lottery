# 建模交付评审报告（t4）

> **⚠ 历史归档声明（2026-10-24 追加）**
> 本文是**交付时点（2026-10-22）的评审快照**，不再回改正文。其中引用的回测数字
> （0.45/0.90/1.54/1.47、测试日 2214、`document_2_3_locked`、`internal_only`）**已被作废**。
> 当前口径以 `data/model.json`、`README.md` 与 `docs/acceptance-report.md §11` 为准。

> 评审人：reviewer-ds ｜ 评审对象：`scripts/build_model.py`（1427 行）+ `data/model.json`（18382 B）
> 被评审任务：t2（py-engineer-ds）｜ 评审依据：`docs/requirements-review.md` §3 schema + 需求 1.2/4.7 节
> **结论：verdict = needs_revision**（1 条 high + 1 条 medium + 2 条 low）

---

## 0. 结论摘要

| 维度 | 结论 |
|---|---|
| 算法正确性（two_digits/factor/ring_distance） | ✅ 与需求 1.2 节逐字符一致 |
| `--selftest` 真实运行 | ✅ 退出码 0，53/53 PASS（评审实测） |
| model.json schema | ⚠️ 结构与 §3 一致，但**仓库内产物已过期**（见 F-2） |
| 降级链真实性 | ✅ 三条路径均实测可跑通（CSV / prior / 在线） |
| 备选分散实现 | ❌ **与前端策略相反，8 个号退化为相邻号**（见 F-1） |
| 路径兼容 / 无绝对路径 | ✅ `Path(__file__).resolve().parent.parent`，无硬编码 |
| λ=120 收缩与描述一致 | ✅ `(c + λ·α)/(W + λ)`，α=0.1；`decay_mode` 已留痕 |

**关键裁定**：脚本逻辑本身已按 captain 裁定修复到位，但**仓库里的 `data/model.json` 是旧版脚本的产物**（时间戳早于脚本修改），两者口径不一致。这是本次最需要处置的问题。

---

## 1. 算法核对（实测）

### 1.1 与需求 1.2 节逐条比对

| 需求 | 实现（build_model.py） | 结论 |
|---|---|---|
| `cents = round(price*100)` | `cents_from_text()` 字符串拆分优先；数字入参走 `int(round(price*100))` | ✅ 更稳健（评审 H-2 首选路径） |
| `jiao,fen = (cents//10)%10, cents%10` | L161-162 完全一致 | ✅ |
| `return fen*10+jiao` | L163 完全一致 | ✅ |
| `f"{x:02d}"` 补零 | `"%02d%02d%02d" % (...)` | ✅ 等价 |
| `7.8 → 8`，格式化 `'08'` | docstring L159 明确标注，selftest 覆盖 | ✅ |
| `ring_distance` | L178-181 与 1.3 节一致 | ✅ |

`--selftest` 实测：`53/53 PASS`，退出码 0。含 7 条核心断言 + `sum(fen)/sum(jiao)/sum(combo)≈1` + 长度校验 + 0.29 浮点陷阱 + `n=0`/`n=N-1` 边界。

### 1.2 环形前缀和（评审 B-4）

`ring_window_sums()` L199-216 使用三倍数组 `p+p+p`，索引 `pre[i+n+h+1] - pre[i+n-h]`，与评审 B-4 定稿完全一致。✅

### 1.3 格映射（评审 B-3）

`build_grid_p()` L275-302：`g = t1*1000 + t2*10 + (t3//10)`，与 B-3 定稿一致。✅

---

## 2. 问题清单

### F-1 ｜ severity: high ｜ 备选分散在后端实现为「相邻号」，与前端策略相反

**问题**

`alternatives()`（L344-391）的放宽顺序是**阈值优先、间距先降到 0**：
`ratio=0.99 → gap 1000→800→600→400→0`，在第一层 gap 就归零。

实测四档备选结果（用仓库 model.json 的 dist 复算）：

| 档位 | relax_level | 实际最小环距 | 要求 |
|---|---|---|---|
| top1000 | 5 | **8** | ≥10000 |
| top3000 | 5 | **4** | ≥10000 |
| top6000 | 5 | **7** | ≥10000 |
| top20000 | 5 | **5** | ≥10000 |

8 个备选实际是 `71001, 70992, 70983, 71014, 70975, 71026, 71037, 70960` —— 全部挤在 71000 附近 ±80 内，**「分散」功能完全失效**。用户按提示「各自认领不同号」后仍会高度集中，直接违背 4.3.4 与评审 B-2 的设计意图。

**根因**：`_pack_alternatives` 的 `min_gap` 语义是「格」距离，而 `num = n*10+j`，格距 1 = 号距 10。脚本把 `min_gap=1000` 当格距传入（=号距 10000）本没错，但放宽序列 `gaps=(1000,800,600,400,0)` 在**第一层就用到了 0**，而 `ratios` 外层循环使 gap=0 的解总是先被采纳。

**实测反证**：保持 gap≥1000 格（号距≥10000）**完全可以凑满 8 个**，只需把阈值降到：

| 档位 | 保号距≥10000 所需 ratio | 8 号 W/max 最小值 |
|---|---|---|
| top1000 | ≤0.80 | 1.000 |
| top3000 | ≤0.80 | 1.000 |
| top6000 | ≤0.80 | 1.000 |
| top20000 | ≤0.90 | 0.909 |

即：**间距优先时，三档的 8 个备选全部保持 100% 峰值窗口质量，最高档也只损失 9.1%**。脚本 docstring 中「固定顺序在任何档位都凑不满」的论断不成立。

**佐证**：前端 `app.js` L33-39 的 `ALT_RULES` 采用相反顺序（先保 `ALT_MIN_GAP=10000`，阈值放到 0），node 实测四档均得到 **9 个号、最小环距 10001~10009、末位唯一**。两个实现策略冲突。

**requiredFix**
1. 把 `alternatives()` 的放宽顺序改为**间距优先**：`gaps=(1000,800,600,400)` 为外层，`ratios=(0.99,0.98,0.95,0.90,0.80,0)` 为内层；仅当全部 gap 层级都无法凑满 8 个时才允许 gap=0 兜底。
2. 增加硬断言：`assert min_ring_distance(nums) >= 10000 or relax_level == LAST_LEVEL`，并把实测最小环距写入 `checks.alternatives[tier].min_gap_actual`。
3. 修正 L349-364 docstring 中「任何档位都凑不满」的错误论断，改为实测结论（需 ratio≤0.80）。
4. 与前端 `ALT_RULES` 对齐，保证前后端对同一 model.json 产出相同备选集合。

---

### F-2 ｜ severity: high ｜ 仓库 model.json 为过期产物，与当前脚本口径不一致

**问题**

| 文件 | 大小 | 最后写入 |
|---|---|---|
| `scripts/build_model.py` | 68164 B（1427 行） | 2026/10/22 **0:08:47** |
| `data/model.json` | 18382 B | 2026/10/22 **0:06:18** |

model.json 早于脚本 2 分半钟，是**旧版脚本产物**。实测其 `backtest.summary` 仍为旧口径：

```json
"top1000": {"hit_rate": 0.002532, "baseline": 0.001999, "lift": 1.2665,
            "verdict": "effective", "model_lift": 2.6005, "n_test_days": 790}
```

而当前脚本产出（我用 `--offline` 在干净目录实跑）为：

```json
"top1000": {"hit": 0.0009, "base": 0.002001, "lift": 0.45, "verdict": "ineffective"}
```

即：**脚本已正确修复，但仓库交付物没重新生成**。后果：
- 字段名 `hit_rate/baseline` ≠ §3 定稿的 `hit/base`；
- top1000 显示 `effective`（1.2665×），与文档 2.3 节权威结论 `ineffective`（0.45×）**直接冲突**；
- `n_test_days=790` vs 锁定 2214，样本口径不同。

**当前未造成用户可见错误**，因前端 `app.js` L687-690 有双重防御：要求 `hit/base/lift` 齐全 **且** `|lift - 锁定值| < 0.02`，当前两条都不满足 → 回退 `TIER_FALLBACK`。**但契约已破**，任何放松防御的改动都会立即把错误结论暴露给用户。

**requiredFix**
1. **重新生成 `data/model.json`**（`--offline` 或在线均可），确认 `backtest.summary` 为 `hit/base/lift/verdict` 四字段且值等于 0.45/0.90/1.54/1.47。
2. 确认 `self_backtest` 独立字段存在（当前脚本已实现），且**不占用** `backtest.summary`。
3. 在 `--selftest` 末尾增加一致性断言：读回落盘的 model.json，校验 `backtest.summary` 字段名与锁定值完全匹配，防止再次交付过期产物。
4. 交付前把「脚本 mtime < 产物 mtime」纳入自检。

---

### F-3 ｜ severity: medium ｜ `checks.used` / `checks.source` 字段缺失，来源信息位置与 §3 不符

**问题**

§3 定稿把来源标记放在 `checks.degraded`，并要求「显式标记 degraded 与来源」。当前实际布局：
- `checks` 下只有 `degraded` / `degraded_reason`，**无 `used` / `source`**；
- 来源信息实际落在**顶层新增的 `data_source`**：`{"used":"online","sources":{...},"range":{...},"note":"..."}`。

该布局本身信息完整、可解释，但：
- 与 §3 定稿的 `checks` 契约不一致，前端若按 §3 读 `checks.used` 会得到 `undefined`；
- 实测 `--offline` 走 CSV 时 `degraded=false`、`used=csv`（合理，数据仍是真实历史）；但 `degraded_reason` 为空字符串，语义未定义。

**requiredFix**
1. 二选一并写进 README：① 在 `checks` 下补 `used` / `source` 冗余字段（与 `data_source` 同步）；② 或正式修订 §3 契约，把来源块定义为顶层 `data_source`，并通知前端按此读取。
2. `degraded=false` 时 `degraded_reason` 应为 `null` 而非空串，或明确文档化为「空串表示未降级」。

---

### F-4 ｜ severity: low ｜ `yearly` 含 2021 年仅 40 个交易日

**问题**

`yearly` 输出 2021~2026 六个年份，但数据区间自 2021-11-08 起，2021 只有 **40 个交易日**（其余年份 191~242）。P(分=0) 在 40 个样本上标准误约 ±5pp，与 242 天年份不可比。前端若直接画趋势条，2021 点会误导。

**requiredFix**：保留 2021（信息真实），但在 `yearly[year][key]` 中已含 `n_days`，要求前端对 `n_days < 120` 的年份加视觉弱化或标注「样本不足」；或在 model.json 增加 `yearly_meta.min_reliable_days = 120`。

---

## 3. 已确认无问题项（供 captain 归档）

| 检查项 | 结论 |
|---|---|
| 路径兼容 | `ROOT = Path(__file__).resolve().parent.parent`，全文件无硬编码绝对路径 ✅ |
| 仅标准库 | 无 `requests`，`urllib.request` + `json` + `math` ✅ |
| Windows GBK 控制台 | `_setup_console()` 强制 UTF-8，实测无 `PYTHONIOENCODING` 也能跑 ✅ |
| λ=120 语义 | `(c + λ·α)/(W + λ)`，α=0.1，docstring 写明 exp 模式半衰期 λ·ln2≈83 交易日 ✅ |
| decay_mode 留痕 | `params.decay_mode='equal'`，另有 `prior_alpha`/`rank_offset` ✅ |
| NaN / Infinity | 原始文本扫描无 `NaN`/`Infinity`/`-Infinity` ✅ |
| 分布和 | 三股 `fen`/`jiao`/`combo` 和均在 1±1e-5 ✅ |
| order 字段 | `[0,1,2]` 对应 600690/688139/300143 ✅ |
| corr 留痕（M-2） | -0.030/-0.075/0.032，均 |ρ|<0.15，未触发加注 ✅ |
| jiao_chi2 | 12.70/7.19/6.10，均 < 16.92 ✅ |
| 降级真实性 | 干净目录 `--offline`+CSV → `used=csv`；无网无缓存 → prior 路径（脚本已修复 NameError）✅ |
| 取整路径 | 字符串拆分优先，0.29 浮点陷阱有断言 ✅ |

---

## 4. 给 py-engineer-ds 的处置顺序

1. **F-1**（先做，逻辑改动）：`alternatives()` 改间距优先，加最小环距断言。
2. **F-2**（必做，交付物）：重跑生成 `data/model.json`，确认 `backtest.summary` 四字段 + 锁定值。
3. **F-3**（契约对齐）：补 `checks.used/source` 或修订契约文档。
4. **F-4**（可选）：`yearly_meta` 或前端弱化。

改完后重跑 `--selftest` 与 `--offline`，并附上 `data/model.json` 中 `backtest.summary` 与 `checks.alternatives` 的实际内容作为证据。

---

*评审报告结束 · reviewer-ds*
