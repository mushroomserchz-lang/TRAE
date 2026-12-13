# HD-Gen：高信息密度 · Token 自适应一步生成架构

> 状态：**架构设计 + 可运行参考实现（toy 规模，已跑通）**。
> 文中所有"生产规模"数字均为**解析推算**，不是实测；toy 实测部分单独标注。
> 目标：替换「扩散 + 多步采样 + CFG」这一现行主流范式，并让生成过程可直接被 vLLM / ollama 式引擎调度。

---

## 1. 一句话定义

**HD-Gen = 熵排序位平面 tokenizer（ERBT） + Token 自适应一步生成器（TAOG） + 面向少步生成的服务引擎（HDE）。**

图像被压成**变长、按信息量排序的二进制位平面 token**（无码本，码率直接以 bit/pixel 计）；
生成器用**一次前向**从噪声直接预测干净 token（x-prediction），再由一个**自校准误差头**决定
**哪些 token 还需要再算一轮**；服务引擎把"一轮去噪"当作"一步 LLM decode"来调度，
并在每轮之后把已收敛 token 从批中剔除。

三个数字（1024²，解析推算，见 §7）：

| | 主流扩散 (SDXL/SD3 类) | HD-Gen |
|---|---|---|
| latent token 数 | 4096 (f8) | **256**（变长，按内容自适应） |
| 前向次数 NFE | 50（CFG 则 100） | **1–3**（无 CFG，guidance 已蒸馏为条件） |
| token-step / 图 | 409,600 | **≈600**（含活跃集压缩） |

---

## 2. 动机：现行范式的三个结构性瓶颈

**(a) 潜空间冗余。** f8 VAE 的 latent 是连续张量，1024² → 4096 个 4 通道 token，
但真实图像在该分辨率下的可压缩信息远低于此。率失真视角下，tokenizer 研究已经表明：
256² 图像在 rFID<2 的条件下最少只需 **32 个 token**（TiTok 2.21、Semanticist 1.21），
而 f8 连续 latent 用了 256 个。冗余直接转化为训练与推理的平方级开销。
BAR (arXiv:2602.09024) 的核心论点正是：**离散/连续的差距主要来自潜空间总比特数，而非离散本身**。

**(b) 多步采样是"用时间换表达力"。** 一步生成的最优解是条件均值 → 落在模式之间、变糊
（SubFlow, arXiv:2604.12273 称之为 *averaging distortion*）；轨迹曲率又使单步离散误差变大
（arXiv:2511.23342）。现有绕法是蒸馏/自一致（MeanFlow、Shortcut、Consistency）或分布级目标
（DMD2、ADD、W-Flow、Drifting）。这些工作把 NFE 压到 1，但仍存在两个未被解决的问题：

1. **一步目标与异构预算从未统一**——MeanFlow/Shortcut 天然支持在任意区间 `[r,t]` 查询平均速度，
   但"不同 token 用不同区间、不同步数预算"的联合训练无人做过；
2. **图像域缺"学习式 per-token 停止时间"**——HSA (arXiv:2605.06892) 是训练自由启发式且只做视频，
   AsyncPatch (arXiv:2606.07079) 给了不同 patch 不同噪声级的 ELBO 但未学最优预算，
   dLLM 侧的 token 级早停（JoT、CAI-DLLM）尚未迁移到图像。

**(c) 服务引擎与少步模型错配。** 现有系统（vLLM-Omni、SGLang-Diffusion、xDiT、TensorRT-LLM VisualGen）
全部为 20–50 步扩散设计：批处理/抢占粒度是 denoising step、缓存类优化（TeaCache/Cache-DiT/PipeFusion）
在少步下收益趋零、paged KV cache 完全失效（扩散无 KV）。
而 1–4 步模型的瓶颈已经转移到**固定成本**（文本编码、解码器、权重带宽）与**单次前向绝对延迟**，
理想引擎应改为：形状分桶 + 预编译/常驻权重 + 阶段解耦 + 低精度，
并需要一个**在线控制器**回答"再算一步值不值"（现有工作仅 CacheScope 有雏形）。

**HD-Gen 的赌注**：如果把 (a)(b)(c) 一起改——**用更少、更密、可自描述长度的离散 token 降低信息量需求，
用 per-token 自适应计算替代全局步数，用为少步而生的调度器替代扩散调度器**——
三者相乘，而不是各自优化。

---

## 3. 架构总览

```
                       ┌──────────── 训练期 ────────────┐
 图像 x ──► ERBT 编码 ──► {bits_i ∈ {-1,1}^B, gate_i ∈ [0,1]}  (按 gate 降序 = 信息量排序)
                 │                    │
                 │                    ▼
                 │            变长 token 序列 (K(x) ≤ K_max)
                 │                    │
                 ▼                    ▼
          ERBT 解码 ◄──────  TAOG 生成器  ◄── 噪声 z ~ N(0,I)，per-token 时间 t ∈ [0,1]^K
          (只吃 kept token)   │  一次前向 = x-prediction
                              │
                              ├─ 误差头 ê_i（自校准）──► 下一轮重噪强度 t_i = clamp(ê_i/τ)
                              └─ 已收敛 token 冻结 ──► 从批中剔除（活跃集压缩）
                                     │
                                     ▼
                       ┌──────────── 推理期 ────────────┐
                       HDE 引擎：paged 潜状态池 + token 预算调度 + 形状分桶
                                     │
                                     ▼
                    OpenAI 兼容 /v1/images/generations · ollama 风格 /api/generate
```

---

## 4. 组件一：ERBT —— 熵排序位平面 Tokenizer

### 4.1 定义

编码器 `E` 输出 `K_max` 个 1D token（register-token 式全局注意力聚合，非 2D 网格），每个 token 为

```
token_i = ( b_i ∈ {-1,1}^B ,  g_i ∈ [0,1] )
```

- `b_i`：**位平面比特**，无码本、无 embedding 表，词表隐式为 `2^B`（B=16 时 65536，B=32 时 4.3e9，
  对应 Infinity 的 2^64 无限词表路线与 BAR 的 bitwise 建模）；
- `g_i`：**重要性门控**，既是解码时的软开关，也是排序键（熵/信息量排序）。

排序后保留 `gate > θ` 或 top-k 个 token → **变长 `K(x)`**。解码器是"重解码器"
（cross-attention 网格 query + 卷积上采样），只消费保留下来的 token。

### 4.2 目标函数（率失真 + 嵌套预算）

```
L = L_rec(x, D(b, g, keep))  +  λ_r · ( R(b, g) − R* )  +  λ_g · ( Σ_i g_i − K* )
      ↑ 失真(L1+MSE，生产版加 LPIPS/对抗)   ↑ 码率约束(bit)      ↑ token 数约束
```

其中 `R(b,g) = Σ_{i,b} H(p̂_{i,b})·g_i`，`λ_r, λ_g` 是**对偶变量**（dual ascent 更新），
`R*, K*` 是显式给定的码率预算与 token 预算。

- **用对偶变量而不是固定权重。** 固定 λ 要么把码率压到 0（比特饱和、STE 梯度死亡、代码永久冻结），
  要么形同虚设。拉格朗日形式让 tokenizer **落在指定的率失真工作点上**——这正是"256 token × 16 bit"
  这种目标规格需要的控制方式，也是本实现能给出可解释 R-D 曲线的前提。
- **码率必须是边际熵，不是编码器后验熵。** 这是实现中最容易踩的坑：
  如果用每个样本的 Bernoulli 后验熵 `H(sigmoid(logit))` 当码率，模型只需把 logit 饱和就能让码率归零，
  而比特依然携带信息——率失真权衡被彻底破坏（我们的第一次训练正是这样塌掉的：
  码率 95 bit → 0 bit，而重建误差几乎不变）。
  正确做法是用**batch 上每个 (token, bit) 位置的边际分布** `p̂_{i,b}` 的熵作为码率：
  若某个比特在所有图像上都相同，它的信息量确实为 0，解码器也无法区分图像，重建损失会迫使它携带变化。
  报告时同时给出**名义 bpp**（文献口径 `N·log₂|C|/(H·W)`）与**熵编码 bpp**（真实码率，文献空白）。
- **二值化用恒等 STE。** `tanh` 代理的梯度是 `1−tanh²`，logit 一饱和就归零，
  而码率惩罚恰恰会把 logit 推向饱和——比特一旦冻结就再也救不回来。恒等 STE 保证位平面在码率压力下仍可训练。
- **门控是软乘子而非仅排序键**：`bits ← bits · g`，`g≈0` 的 token 不携带信息，
  配合 token 数约束形成真实的"token 数 ↔ 失真"权衡；否则排序是任意排列，嵌套预算训练退化为
  "解码器对任意子集鲁棒"，率失真曲线是平的（第一次训练的第二个症状）。
- **嵌套预算训练**：每个 batch 随机采样 `k ~ U{1..K_max}`，只保留 top-k token 送解码器，
  使解码器对任意前缀长度鲁棒，并迫使 `g` 学到真实的信息量排序（FlexTok / One-D-Piece 的 tail-drop 思路）。

### 4.3 为什么"信息密度"更高

| 机制 | 效果 |
|---|---|
| 1D register token 而非 2D 网格 | token 数与图像面积解耦，按内容分配预算 |
| 位平面替代码本索引 | 无码本崩塌、无 embedding 表；每 token 承载 B bit 而非 log₂\|C\| bit 且码本利用率低 |
| 可微熵码率项 | 逼迫每个 bit 携带信息，冗余 bit 被压到 0（可实测熵编码 bpp） |
| 门控 + 排序 | 简单区域自动少 token，复杂区域自动多 token（AdaTok 式的自适应预算，但由单次前向的门控给出，无需 RL 搜索） |

### 4.4 诚实的代价

- 1D token 失去空间对应 → 局部编辑/区域可控性弱（文献空白 #3）；
- 解码器必须重 → 解码 GMACs 与延迟转嫁到解码侧（少步模型下这是固定成本，必须单独优化，见 §6）；
- 位平面并行预测引入条件独立误差 → 生产版需要 bitwise 自纠错（Infinity 的做法）或在生成侧用多轮 refine 吸收（TAOG 正好提供这个机制）。

---

## 5. 组件二：TAOG —— Token 自适应一步生成器

### 5.1 参数化

生成器是**双向** transformer（无因果掩码 → 完全并行，无 KV cache）：

```
(bits, gate) = TAOG(z, t, c)      z ∈ R^{K×(B+1)} 噪声,  t ∈ [0,1]^K **per-token 时间**,  c 条件
```

- **x-prediction**：直接输出干净目标（位平面 logits + 门控），不做速度/噪声预测。
  依据 JiT (arXiv:2511.13720) 与 pMF (arXiv:2601.22158)：大 patch / 高维潜空间下
  预测噪声会崩溃，预测 x 才稳健；且 x-prediction 天然支持"任意噪声级一步跳到数据"。
- **per-token 时间**：每个 token 独立拥有噪声级 `t_i`，因此"某 token 还需多少计算"是一个连续量。
- **guidance 蒸馏为条件**：CFG 的两倍开销被消除——训练时以 `p_uncond` 概率把条件置空并置 `guidance=0`，
  推理时只用一次前向（iMF, arXiv:2512.02012 的做法）。

### 5.2 训练目标

```
L = BCE( logits , y )                                  ← 位平面是"决策"问题，不是回归问题
  + λ_c · ‖ σ(logits(z_t,t)) − sg[ σ(logits(z_t',t')) ] ‖²   ← 噪声级自一致 (t' < t，同一 ε)
  + λ_e · | ê − e |                                    ← 误差头自校准
```

关键点：**BCE 而非 MSE**。回归型一步生成的最优解是条件均值（变糊），而位平面是二值决策，
用 BCE 训练 + 阈值/采样读出，天然避免模式平均——这是"离散 + 一步"组合的核心理由，
与 BAR/Infinity 的 bitwise 结论一致。

误差头的监督信号是**免费**的：同一次前向即可算出当前一步估计的残差
`e_i = mean_c |σ(logits_i) − y_i|`，误差头去拟合它（stop-grad）。

### 5.3 推理：自适应少轮精修

```
第 1 轮：z ~ N(0,I), t = 1  →  ŷ = σ(TAOG(z, t=1, c))        # 一次前向 = 完整一步生成
第 j 轮：t_i ← clamp(ê_i / τ, 0, t_max)
         若 t_i < t_min                      → token i 冻结，**移出活跃集**
         若 ê_i 未比上一轮下降至少 (1−γ)      → token i 冻结（收益递减）
         否则 z_i = (1−t_i)·ŷ_i + t_i·ε   →  ŷ_i = σ(TAOG(z, t, c))
```

- `τ` 是**运行时速度/质量旋钮**，无需重训：τ 大 → 重噪弱 → 更少轮数；τ 小 → 更精细。
- 停止条件是**预测误差**而非启发式速度准则，这是 HSA 所缺的"学习式预算"。
- **收益递减判据**是必要的：不同任务的误差地板不同（toy 上 0.05，真实数据可能 0.005），
  纯阈值规则要么永不停止、要么从不精修；"上一轮没改善就停"不需要知道误差地板，
  正好对应服务系统研究中的空白——**"再算一步值不值"的在线控制器**（CacheScope 是唯一雏形）。
- 冻结 token 直接退出计算 → 第 2 轮起算力按活跃集收缩（MoDDiT/DyDiT++ 的路由思想，
  但路由信号来自生成质量本身而非额外训练的 router）。
- 读出：`bits = sign(logits)`，或对低置信 bit 做 Bernoulli 采样以覆盖多模态。

### 5.4 与现有工作的差异

| 能力 | MeanFlow/Shortcut | HSA | AsyncPatch | MoDDiT | **TAOG** |
|---|---|---|---|---|---|
| 一步生成 | ✅ | ❌(多步) | ❌ | ❌ | ✅ |
| per-token 异构时间 | ❌ | ✅(启发式) | ✅(ELBO) | ❌ | ✅ |
| **学习式停止时间** | ❌ | ❌ | ❌ | 部分(路由) | ✅（自校准误差头） |
| 运行时质量旋钮 | ❌ | 阈值 | ❌ | ❌ | ✅（τ） |
| 离散/位平面目标 | ❌ | ❌ | ❌ | ❌ | ✅ |

---

## 6. 组件三：HDE —— 为少步生成而生的服务引擎

### 6.1 与 LLM 引擎的对应关系

| LLM 引擎概念 | HDE 中的对应物 |
|---|---|
| prefill | 文本编码 + 第 1 轮（全 token 一步生成） |
| decode step | 第 j 轮精修（**只含活跃 token**） |
| paged KV cache | paged 潜状态池（每请求按页存 `est/err/active`，无需 KV） |
| token budget 调度 | 潜 token 预算连续批处理（`TokenBudgetScheduler`） |
| CUDA graph 分桶 | 按 `(K, 轮数)` 形状分桶后预编译 |
| speculative decoding | **误差头即 draft**：它预测"再算一轮值不值"，是天然的无损投机判据 |

### 6.2 少步下的调度原则（与扩散引擎相反）

1. **形状分桶而非跨分辨率拼批**：请求按 token 数分桶，桶内拼批，桶间抢占；
2. **活跃集压缩**：每轮把冻结 token 从张量中剔除，用 varlen attention 避免 padding 浪费；
3. **固定成本一等公民**：文本编码 / ERBT 解码 / 权重装载做阶段解耦与独立扩缩（SGLang stage 分离思路）；
4. **权重带宽受限而非算力受限**：1-NFE 时杠杆是量化（FP8/FP4，甚至 1.58-bit，因为潜空间本身是二值的）
   与融合核，而不是缓存；
5. **准入按整请求**：一次请求 = 1–3 次前向，按 deadline 排队，不做 step 级抢占。

### 6.3 已实现（参考实现 `hdgen/engine.py`）

`PagedLatentStore`（页式潜状态池）、`TokenBudgetScheduler`（潜 token 预算连续批处理）、
活跃集压缩 + padding 掩码批前向、per-token 重噪预算更新、请求生命周期与统计。

---

## 7. 成本分析（解析推算，非实测）

每张 1024² 图像的 **token-step**（一个 token 通过网络一次）：

| 系统 | token 数 | NFE | token-step | 相对 SDXL 类 |
|---|---:|---:|---:|---:|
| SDXL/SD3 类扩散 (f8, 50 步, CFG) | 4096 | 100 | 409,600 | 1× |
| FLUX 类 (f8, 28 步, 蒸馏 CFG) | 4096 | 28 | 114,688 | 3.6× |
| SANA 类 (f32 深压缩, 20 步, CFG) | 1024 | 40 | 40,960 | 10× |
| 一步蒸馏扩散 (f8, 1 NFE) | 4096 | 1 | 4,096 | 100× |
| **HD-Gen (256 token, 均 2 轮, 无 CFG)** | 256 | 2 | **512** | **800×** |
| **HD-Gen + 活跃集压缩 (第 2 轮仅 ~30% 活跃)** | 256 | 1.3 | **≈333** | **1230×** |

> 注意：这只是**网络 token-step** 的比较，不含文本编码与解码器固定成本。
> 少步模型下解码器可能占总延迟的 30–50%，因此 §6.2(3) 的阶段解耦是必需的，
> 否则上面的加速比会被固定成本吃掉。

---

## 8. 规模化路线图（如何把它变成真正的文生图模型）

| 阶段 | 内容 | 关键风险 |
|---|---|---|
| S0 | ERBT 在 ImageNet-256 上训到 32–64 token、熵编码 bpp + rFID 帕累托前沿 | 1D token 的 PSNR 偏低（文献普遍 18–22 dB），需确认生成侧不敏感 |
| S1 | TAOG 在 ImageNet-256 类条件上验证：1-NFE FID、轮数-质量曲线 | 一步 + 离散是否会模式塌缩；必要时加 DMD2 式分布匹配 + 对抗项 |
| S2 | 换文本条件（T5/UMT5 embedding），guidance 蒸馏为条件 | 长 prompt、多主体组合在 1-NFE 下的掉点（现有工作掉 20–40% GenEval） |
| S3 | 1024² 高分辨率：分层 token（全局结构 token + 局部细化 token） | ≥1024px 少 token 区间是文献空白（64 token 最好 rFID 2.40） |
| S4 | 解码器蒸馏为 1–2 步轻量解码器；权重 FP8/1.58-bit 量化 | 解码器质量/延迟帕累托 |
| S5 | HDE 引擎 CUDA graph 分桶 + varlen attention + 阶段解耦 | 与 vLLM-Omni / SGLang 现有管线的对接方式 |

---

## 9. 实验验证计划

**必测指标**（对标文献口径）：

1. **信息密度**：名义 bpp 与**熵编码 bpp**（文献空白，务必报）、token 数、rFID、PSNR/LPIPS；
2. **生成质量**：ImageNet-256/512 的 FID、IS、Precision/Recall（一步模型 FID 与 P/R 已明显脱钩，必须同时报）；
3. **速度**：NFE、**token-step/图**、真实墙钟延迟（含文本编码与解码）、吞吐；
4. **自适应计算**：轮数分布、活跃集曲线、τ 的质量-速度帕累托；
5. **系统**：批大小 vs 吞吐、形状异构下的 SLO 达成率、压缩带来的延迟下降。

**必做消融**：

| 消融 | 验证的假设 |
|---|---|
| BCE vs MSE 读出 | 离散决策确实消除模式平均 |
| 误差头 vs 全局固定轮数 vs HSA 式速度启发式 | 学习式预算优于启发式 |
| 门控排序 vs 随机保留 vs 固定预算 | 熵排序是密度来源 |
| 有无自一致项 | 噪声级一致性对 1-NFE 的贡献 |
| 活跃集压缩 vs 全量重算 | 压缩不损质量（等价性检查） |

---

## 10. 风险与失败模式（诚实清单）

1. **解码器成为新瓶颈**：1D 高压缩 token 的解码器很重，若不蒸馏，端到端加速会被吃掉；
2. **1-NFE 的质量天花板**：当前 1-NFE 在 1024² 文生图上仍落后多步教师（GenEval 0.74 vs 多步 ~0.8+），
   HD-Gen 的自适应精修正是为此设计，但能否补齐差距**未经证明**；
3. **位平面并行预测的条件独立误差**可能需要显式 bitwise 自纠错；
4. **变长 token 与形状分桶的张力**：变长提升密度但破坏形状同质性，需靠分桶 + varlen 解决；
5. **可编辑性差**：1D token 难以做区域编辑/补全；
6. **本仓库的验证范围有限**：CPU toy 规模（32×32、16 token、3M 参数、程序化图形），
   只验证了**算法可运行、训练收敛、调度与压缩逻辑正确**，未验证任何真实数据集上的质量指标。

---

## 11. 参考实现与复现

```
hdgen/
  hdgen/common.py      Transformer block / 位平面二值化 / 可微熵
  hdgen/tokenizer.py   ERBT：编码、门控排序、嵌套预算解码、率失真损失
  hdgen/generator.py   TAOG：per-token 时间、x-prediction、自校准误差头、自适应精修采样
  hdgen/engine.py      HDE：paged 潜状态池、token 预算调度、活跃集压缩
  hdgen/server.py      OpenAI 兼容 /v1/images/generations + ollama 风格 /api/generate
  hdgen/data.py        程序化图形数据（免下载）
  scripts/train_toy.py 两阶段训练（tokenizer → 生成器）
  scripts/bench.py     率失真曲线 + 引擎基准 + 解析成本对比
```

```bash
python3 scripts/train_toy.py --steps-tok 400 --steps-gen 600 --bs 16   # CPU 可跑
python3 scripts/bench.py                                               # 指标汇总
python3 -m hdgen.server --port 8017                                    # 起服务
curl -s localhost:8017/v1/images/generations -d '{"prompt":"a red disc","n":2,"tau":0.1}'
```

---

## 12. 关键参考文献

**一步/少步生成**：MeanFlow (2505.13447)、Improved MeanFlow (2512.02012)、pMF (2601.22158)、
Shortcut Models (2410.12557)、sCM (2410.11081)、DMD2 (2405.14867)、ADD (2311.17042)、
W-Flow (2605.11755)、Drifting (2602.04770)、AlphaFlow (2510.20771)、SANA-Sprint (2503.09641)。

**Tokenization / 信息密度**：TiTok (2406.07550)、FlexTok (2502.13967)、Semanticist (2503.08685)、
One-D-Piece (2501.10064)、DC-AE (2410.10733) / DC-AE 1.5 (2508.00413)、VA-VAE (2501.01423)、
MaskBit (2409.16211)、Infinity (2412.04431)、BAR (2602.09024)、AdaTok (2606.07185)、
REPA-E (2504.10483)、R-D 视角综述 (2609.02107)。

**自适应计算**：HSA (2605.06892)、AsyncPatch (2606.07079)、AsynDM (2510.04504)、
MoDDiT (2610.28086)、DiffRatio-MoD (2412.16822)、DyDiT++ (2504.06803)、Seaweed-APT (2501.08316)。

**服务系统**：vLLM-Omni (2610.09307)、SGLang-Diffusion、xDiT (2411.01738)、PipeFusion (2405.14430)、
TeaCache (2411.19108)、CacheScope (2610.12530)、PatchedServe (2501.09253)、TetriServe (2510.01565)、
SynerDiff (2605.08835)、Difflet (2610.23047)。
