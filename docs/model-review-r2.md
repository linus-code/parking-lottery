# 建模交付复审报告（round 2 · t10）

> **⚠ 历史归档声明（2026-10-24 追加）**
> 本文是**交付时点（2026-10-22）的评审快照**，不再回改正文。其中引用的回测数字
> （0.45/0.90/1.54/1.47、测试日 2214、`document_2_3_locked`、`internal_only`）**已被作废**。
> 当前口径以 `data/model.json`、`README.md` 与 `docs/acceptance-report.md §11` 为准。

> 评审人：reviewer-ds ｜ 对象：`scripts/build_model.py`(81139 B, sha16 `4896E50618756460`) + `data/model.json`(27060 B, sha16 `3D1363D0377E3AAF`)
> 被评审任务：t9（闭环 t4 needs_revision）｜ 依据：`docs/requirements-review.md` §3 + 需求 1.2/4.3.4/4.7
> **结论：verdict = needs_revision**（1 high + 2 medium + 1 low）

---

## 0. 复审方法声明

本次**不采信** t7/t8/t9 的 output 转述。全部结论来自对**当前字节**的独立执行：
① 独立复算号码环距（不读 `checks` 字段）；② 12 组变异测试直接调用 `validate_model()`；
③ 自检断言逐条静态提取 + 运行时核对；④ 指纹比对；⑤ 并发写入观测。

---

## 1. t4 原 findings 逐条闭环

| ID | 原问题 | 结论 | 当前字节证据 |
|---|---|---|---|
| **F-1** | 备选分散失效（最小环距 4~8） | **部分修复** | 真实号距已达标（见 §2），但**主推荐号混入备选**（见 F-1 新） |
| **F-2** | 仓库 model.json 为过期产物 | **已修复** | `backtest.summary` 四档 `hit/base/lift/verdict`，值 0.45/0.90/1.54/1.47，`top1000.verdict=ineffective`（L1330 `validate_model` 亦硬校验）；`self_backtest.authority=internal_only`，`app.js` 零引用（实测 `'self_backtest' in app.js == False`） |
| **F-3** | `checks` 缺 used/source；`degraded_reason` 空串 | **已修复** | `checks.used='online'`、`checks.source='sina'`、`checks.degraded=False`、`checks.degraded_reason=None`（不再为空串） |
| **F-4** | `yearly` 含 2021 仅 40 交易日，无样本量弱化 | **未修复** | `yearly['2021']['haier_smart'].n_days == 40`，其余 191~242。数据侧已提供 `n_days`，但**前端未见弱化**（属 t5 范围，本报告仅记录） |

**F-2 补充**：验收报告 §1 指纹表记载 `data/model.json` = `CB0B179745467AA2`（00:18:53），当前实际为 `3D1363D0377E3AAF`（00:21:54）。两者同为 27060 B 但内容不同 → **指纹表已过期**，见 M-1。

---

## 2. F-1 独立复算（不读 checks 字段）

方法：`ring_distance` 两两比较 `alternatives()` 返回的 8 个实际 `num`。

| 档位 | count | 真实最小号距 | ≥10000 | 末位唯一 | 号码列表 |
|---|---|---|---|---|---|
| top1000 | 8 | **10008** | ✅ | ✅ | 71001, 11002, 49993, 271004, 39985, 211006, 90987, 871000 |
| top3000 | 8 | **10009** | ✅ | ✅ | 73001, 13002, 50983, 40974, 273005, 213006, 91007, 873000 |
| top6000 | 8 | **10006** | ✅ | ✅ | 75981, 14982, 44993, 275984, 55005, 214986, 34987, 94000 |
| top20000 | 8 | **10011** | ✅ | ✅ | 30001, 60002, 40013, 70884, 80895, 19986, 90907, 230000 |

**分散度本身已真正修复**（t4 时为 4~8，现为 10006~10011）。`checks.alternatives` 四档 `num_min_gap=10008/10009/10006/10011`、`grid_min_gap=1001`、`quality_ratio=0.859/0.859/0.889/0.910` 与实测一致，字段未虚报。

**但发现新缺陷 → F-1（high）**：每个档位的 `nums[0]` **就是主推荐号本身**，`ring_distance(primary, nums[0]) == 0`。即"8 个备选"实际只有 **7 个独立备选**。

---

## 3. 变异测试（validate_model 真实拦截能力）

方法：`importlib` 加载脚本 → `deepcopy` 当前 model.json → 注入破坏 → 直接调用 `validate_model()`（**不经过会重新生成产物的入口**，避免 captain 先前踩过的测试方法错误）。

| # | 注入破坏 | 拦截 | 报错摘要 |
|---|---|---|---|
| 1 | `alternatives.top6000.count = 7` | ✅ | count 必须为 8（实际 7） |
| 2 | `num_min_gap = 9999` | ✅ | num_min_gap=9999 < 10000 |
| 3 | `min_gap = 0`（静默放宽） | ✅ | min_gap=0（违反 F-1） |
| 4 | `top1000.verdict = 'effective'` | ✅ | 与锁定 lift=0.45 推导不符 |
| 5 | `top6000.lift = 1.69` | ✅ | 与锁定值 1.54 不一致 |
| 6 | `summary` 字段名改回 `hit_rate` | ✅ | hit 缺失 / 不得使用旧字段名 |
| 7 | `self_backtest.authority = 'public'` | ✅ | 必须为 internal_only |
| 8 | `checks.used = 'weird'` | ✅ | 必须为 online/offline/prior |
| 9 | `degraded=true` 且 `reason=''` | ✅ | degraded=true 时 reason 不得为空 |
| 10 | `dist.combo` 少一项 | ✅ | combo 长度必须为 100 |
| 11 | `universe.order = 5` | ✅ | order 必须为 0/1/2 |
| 12 | `grid_min_gap = 1000` | ✅ | 1000 < 所用间距档 1001 |

**拦截率 12/12。`validate_model` 的硬校验是真实的、有效的。**

---

## 4. 问题清单

### F-1 ｜ severity: high ｜ 主推荐号混入 8 个备选，实际仅 7 个独立备选

**问题**

`alternatives()` L450 的候选循环从 `order[0]` 开始，而 `order` 按 `-W[i]` 降序排列，`order[0]` **恒为 argmax W 即主推荐格**，且循环未排除它：

```python
order = sorted(range(n_total), key=lambda i: (-w[i], i))   # L444，order[0] = 主推荐格
...
for n in order:                                            # L450，从主推荐格开始
    if gap > 0 and any(ring_distance(n, m, n_total) < gap for m in picked): ...
    picked.append(n)                                       # 第一个入选的就是主推荐格
```

实测四档 `nums[0] == recommend_num`（71001/73001/75981/30001），`ring_distance(primary, nums[0]) == 0`。

**为什么 75 条断言没发现**：L929 只验 `len(set(nums)) == len(nums)`（备选**内部**互异），没有断言"备选不含主推荐号"。`_pack_alternatives` 的 `num_min_gap` 同样只在备选内部两两计算，**未计入与主推荐号的距离**，因此 `checks.num_min_gap=10006~10011` 看似达标，掩盖了主推号距离为 0 的事实。

**前端已正确处理**：`app.js` L610 `for (var n = 0; n < N; n++) { if (n !== primaryN) { order.push(n); } }` 明确排除主推荐格。**前后端在此处行为不一致**——前端 8 个真备选，后端 7 个真备选 + 1 个重复主推。

**用户影响**：若页面或其他消费者直接渲染 `model.json` 的 alternatives（而非自行计算），用户会看到主推荐号在"备选"里重复出现，8 个位置只有 7 个可用号码，直接削弱"多人同号并列"的缓解效果——这正是 4.3.4 的核心目的。

**requiredFix**
1. `alternatives()` 增加参数 `exclude_grid`（主推荐格号），在 `order` 构建时排除：`order = [i for i in sorted(...) if i != primary_grid]`；`_pack_alternatives` 亦需接收并在 `num_min_gap` 计算中纳入主推荐号。
2. 自检新增断言：「备选不得包含主推荐号」+「`ring_distance(primary, each_alt) >= ALT_MIN_NUM_GAP`」。
3. `validate_model` 增加：`alternatives[tier].recommend_num not in [alt nums]`。
4. 与 `app.js` L610 口径对齐，前后端产出同一备选集合。

---

### F-2 ｜ severity: medium ｜ `validate_model` 拦不住磁盘产物被篡改，验收报告表述夸大保护范围

**问题**

`validate_model` 仅在脚本生成流程内被调用（L1630；另一处 L1011 校验降级模型），校验的是**内存中新构建的对象**。实测：

- 把 `data/model.json` 的 `top1000.verdict` 改成 `effective`、`lift` 改成 `1.27`；
- 直接部署（不跑脚本）→ `validate_model` **从不执行**，坏数据原样上线；
- 跑 `--offline` → exit=0、75/75 PASS，脚本**重新生成并覆盖**坏文件，同样不会报告"磁盘文件曾被篡改"。

且脚本**无 `--validate-only` 模式**（`--help` 实测无 validate/check/verify 选项；argparse 仅 `--selftest/--offline/--force-degraded/--no-backtest/--decay/--no-cache/--quiet`）。

**严重度判定 medium**（非 high）：正常流程是"改脚本 → 跑脚本 → 生成产物"，手工改 JSON 非预期路径；但验收报告 §"validate_model 硬校验"的表述**夸大了保护范围**——它拦的是"脚本逻辑被改坏"，不是"产物被篡改"。

**requiredFix**
1. 给脚本加 `--validate-only`：只读 `data/model.json` 跑 `validate_model`，**不重新生成、不写入**，失败即 stderr + exit 1。
2. 验收报告改写该表述，明确"校验作用于脚本构建的内存对象；产物完整性依赖 `--validate-only` / 指纹比对"。
3. 可选：在 `--selftest` 末尾追加"回读落盘文件并校验"步骤。

---

### M-1 ｜ severity: medium ｜ 验收报告 §1 指纹表与实际产物不一致

**问题**

| 来源 | SHA256 前 16 位 | 大小 | 修改时间 |
|---|---|---|---|
| 验收报告 §1 记载 | `CB0B179745467AA2` | 27060 B | 2026-10-22 00:18:53 |
| 当前实际 | `3D1363D0377E3AAF` | 27060 B | 2026-10-22 00:21:54 |

大小相同、内容不同，说明报告签核后产物又被重新生成过一次。指纹表因此**失去防篡改意义**——这正是 t4 F-2"过期产物"问题的同型复发。

**另附并发写入观测**：复审期间 `data/model.json` 出现过 **12590 B 的残缺中间态**（mtime 00:33:22），随后恢复为 27060 B。说明当前写入非原子（`write_json` 直接覆盖），若此时有读者（浏览器/验收脚本）读取，会拿到截断 JSON。

**requiredFix**
1. 验收报告 §1 指纹表在**最终冻结后**重新生成并复核，确保与磁盘一致。
2. `write_json` 改为原子写：先写 `model.json.tmp` → `os.replace()` 覆盖，避免中间态被读到。
3. 冻结后由独立方（非脚本作者）执行一次 `--validate-only` + 指纹比对。

---

### F-4 ｜ severity: low ｜ `yearly` 2021 年仅 40 交易日，未做样本量弱化

**问题**：`yearly['2021']['haier_smart'].n_days == 40`（其余 191~242），P(分=0) 标准误约 ±5pp，与 242 天年份不可比。数据侧已提供 `n_days`，但页面未见弱化处理。

**requiredFix**：前端对 `n_days < 120` 的年份加视觉弱化或角标「样本不足」；或在 `model.json` 增 `yearly_meta.min_reliable_days=120`。（本项属 t5 范围，此处仅记录闭环状态）

---

## 5. 75 条断言覆盖性抽查

静态提取到 **54 条**具名断言 + 四档循环展开 **21 条**（`备选凑满/互异/末位/格距/号距/未静默 gap=0/quality_ratio` × 4 档 − 7 条已计入） = **75**，与运行时 `75/75` 一致。

| 契约点 | 覆盖 | 断言位置 |
|---|---|---|
| 因子 two_digits / factor / 7.8→'08' | ✅ | L853-858, 862-864 |
| 环形距离（1 / 500000 / 对称 / 0） | ✅ | L867-872 |
| 名次换算 rank_to_k / P(≤K) | ✅ | L875-879 |
| h = ceil(K/10) | ✅ | L879 |
| **三倍数组前缀和 vs 暴力** | ✅ | L893, 895-896 |
| 贝叶斯收缩 / 衰减半衰期 | ✅ | L901-903 |
| **格映射 build_grid_p 长度/和为1/全格非零** | ⚠️ 部分 | L910-912 验了长度与归一，但**未直接断言 `g=t1*1000+t2*10+(t3//10)` 映射式**（仅通过"全格非零"间接体现） |
| 偏移权重 | ✅ | L915 |
| 四档备选 count / 互异 / 末位 / 格距 / 号距 / gap>0 / quality | ✅ | L926-947（4 档展开） |
| **备选不含主推荐号** | ❌ **缺失** | 无（导致 F-1 未被发现） |
| backtest 四档锁定值 + 字段名 | ✅ | L988-1005 |
| **self_backtest.authority** | ❌ **缺失** | 自检未断言；仅 `validate_model` 校验 |
| **checks.used / source 语义** | ❌ **缺失** | 自检未断言；仅 `validate_model` 校验 |
| degraded / degraded_reason | ⚠️ 部分 | L1013 仅验 `degraded == True`；**未验 `degraded_reason` 非空语义** |

**未覆盖项汇总**：①备选不含主推荐号（**已致实际缺陷**）；②`self_backtest.authority`；③`checks.used`/`source` 取值域；④`degraded_reason` 语义；⑤格映射公式的直接断言。其中 ②③④ 由 `validate_model` 兜底（变异测试 #7/#8/#9 均被拦截），风险较低；①与⑤是真实缺口。

---

## 6. 对 captain 两项裁定的独立意见

### 裁定一：回测双轨制（summary 承载文档锁定值，自产回测移入 self_backtest 且禁止页面展示）

**部分同意，但认为「禁止展示」过度。**

同意部分：`backtest.summary` 承载文档 2.3 节锁定值（0.45/0.90/1.54/1.47）是**正确的**。理由：文档 2.3 节基于 6 切点 × 2214 测试日，是唯一有样本外验证的权威结论；脚本自产回测仅 790 测试日（约为 1/3），且 top1000 得 1.27× effective，与文档结论**方向相反**。若两者混在同一字段，页面必然展示错误的"前 1000 名有效"，直接违反需求第 6 章"必须明示高排名档位无优势"的诚实性红线。**将自产回测隔离到 `self_backtest` 并标 `authority=internal_only` 是合理的工程处理。**

**但反对「禁止页面展示」**：这是把"信息"和"结论"一起藏起来。更诚实的做法是**两者都展示但明示口径差异**：

> 「文档 2.3 节（6 切点 × 2214 测试日）：前 6000 名 1.54× ｜ 本机自算（6 切点 × 790 测试日）：1.69×。样本量约为文档口径的 1/3，仅作内部佐证，不构成独立结论。」

理由有三：①自产回测与文档方向一致的三档（top3000/6000/20000）本身就是**独立复现**，对可信度是加分项；②唯一冲突的 top1000 恰恰暴露了"小样本下高排名档位噪声极大"这一**真实风险**，藏起来反而降低了风险披露质量；③需求第 6 章第 1 条就写着"不预测因子、只优化靠近"，页面已有足够语境承载双口径。

**建议**：保留双轨制的字段隔离（`backtest.summary` = 权威，`self_backtest` = 内部），但 P1 在诚实面板加一行"本机自算 vs 文档口径"对照，并明示样本量差异。这比单纯禁止展示更符合需求第 6 章的精神。

### 裁定二：备选号距以 10000（号码层面）为准，而非格距 1000

**完全同意，且这是唯一正确的读法。**

需求 4.3.4 原文：「贪心挑选彼此**环形距离 ≥ 10000**、且末位不重复的 8 个号」。上下文主语是"**号**"（8 个号），"环形距离"在需求 1.3 节定义为 6 位数字层面的 `min(|a-b|, N-|a-b|)`，作用对象是**号码**。格距 1000 只是 4.3.2 引入的内部数据结构（每格宽 10 个号码），**不是需求语言**，不能反过来覆盖原文。

实现层的关键推导也成立：`num = n*10 + j`，`j` 在 8 个备选间轮转 0..7，故 `号距 = 格距*10 - |j_a - j_b| ≥ 格距*10 - 7`。要 `号距 ≥ 10000` 需 `格距 ≥ 1000.7` → **取 1001**。若沿用 1000，最坏号距只有 `1000*10 - 7 = 9993`，**确实达不到**。实测 `grid_min_gap=1001` 时号距 10006~10011，且 `quality_ratio` 与格距 1000 完全相同（0.8590/0.8590/0.8892/0.9102），即提到 1001 是**零质量代价**。

**结论**：`ALT_MIN_GRID_GAP=1001` 是对需求原文的正确实现，captain 的理解无误。

---

## 7. 关于 t6 验收报告过早签核

**属实，应指出。**

验收报告在 `data/model.json` 仍处于变动状态时即完成签核：报告 §1 记载指纹 `CB0B179745467AA2`（00:18:53），而产物在 00:21:54 又被重新生成（`3D1363D0377E3AAF`），且复审期间还观测到 12590 B 的残缺中间态。**指纹表是防篡改的锚点，锚点本身对不上，签核的证明力就不成立。**

更关键的是：t4 已判 needs_revision（含 F-1 备选分散失效这一 high），而 t6 把依赖从 t4 改为 t9+t5，等于**把一个失败的质量门从链路上摘掉而非重新立一道**。captain 已主动承认这一流程问题并建 t10 补位，这个处理是恰当的；但验收报告应显式记录"t4 needs_revision → t10 复审"的链路，而非呈现为一路绿灯。

**建议**：本轮修复完成后，由独立方在冻结产物上重跑 `--validate-only` + 指纹比对，再重新签核验收报告 §1。

---

## 8. 结论

`validate_model` 的硬校验**经 12 组变异测试全部拦截，是真实有效的**；F-2/F-3 已修复，F-1 的分散度本身也已真正达标（号距 10006~10011）。

但**主推荐号混入备选**（F-1 新，high）是一个真实的用户可见缺陷，且恰好落在 75 条断言的覆盖盲区里——这说明"断言数量 75"不等于"契约覆盖完整"。叠加 `validate_model` 拦不住磁盘篡改（F-2，medium）与验收报告指纹表过期（M-1，medium），**当前状态不宜直接签核通过**。

**verdict = needs_revision**。三项修复（F-1 排除主推号 + 补断言、F-2 加 `--validate-only`、M-1 冻结后重出指纹）均属小改动，预计一轮可闭环。

---

*复审报告结束 · reviewer-ds*
