# 规格契约 · `maritime_rag_guard`

## 1. 模块边界与严格 DAG 依赖

1. `engine_dialog_norm` → 仅依赖 `core.maritime_wal`。输入多轮对话列表，输出 `NormalizedDialogBundle`（保留每个 token 的原始 `[char_start, char_end)`、`[utf8_byte_start, utf8_byte_end)` 偏移及指代消解表）。
2. `circular_rev_index` → 仅依赖 `core.maritime_wal`。管理船级社通函修订链、半开 `[effective_from, effective_until)` UTC 区间、修订环路 DAG 检测与 ACL/版本 CAS 乐观锁。
3. `vessel_acl_filter` → 依赖 `core.maritime_wal`、`circular_rev_index.contracts`。在检索评分之前按 `vessel_class` 与 `endorsements` 前置裁剪条款，输出 `AclFilterResult`（当可访问文档数为 0 时显式返回 `ACL_EMPTY_CANDIDATE_POOL`）。
4. `obsolete_notice_cut` → 依赖 `core.maritime_wal`、`circular_rev_index.service`。依据修订链与查询时刻裁剪已废止（`SUPERSEDED`/`WITHDRAWN`/过期）通函，保证下游候选集零废止条目。
5. `hull_hybrid_search` → 依赖 `core.maritime_wal`、`engine_dialog_norm.contracts`、`vessel_acl_filter.contracts`、`obsolete_notice_cut.contracts`。仅在通过权限与废止裁剪的候选条款上执行 BM25 + 特征余弦投影混合检索，以 RRF 秩融合（对单路原始分乘以任意正常数不变）与 IPS 位置纠偏输出排序命中，并使用 Max-shifted LogSumExp/Softmax 处理极端对数几率。
6. `quote_span_builder` → 依赖 `core.maritime_wal`、`engine_dialog_norm.contracts`、`hull_hybrid_search.contracts`、`obsolete_notice_cut.contracts`。从通函原文切片校验 `[char_start, char_end)` 引文范围并二次核验零废止通函引用。
7. `maritime_qa_ledger` → 依赖各上游子包公开 `service`/`contracts`，生成并落账 `TroubleshootingBasisSheet` 与配置摘要指纹，支持修订升级后回放对比。

## 2. 核心算法公式与数值不变量

- **RRF 倒数秩混合融合**：$\text{RRF}(d) = \frac{1}{k + r_{\text{bm25}}(d)} + \frac{1}{k + r_{\text{vec}}(d)}$（$k=60$），天然屏蔽 BM25（`0..30`）与余弦（`-1..1`）量纲差异，任一路原始分放大 `1000x` 后排序严格不变。
- **Max-shifted LogSumExp / Softmax**：给定对数几率 $z \in [-500, 500]$，令 $m = \max(z)$，计算 $m + \log \sum \exp(z_i - m)$ 与归一化概率，保证不出现 `NaN/Inf`。
- **UTF-8 字符与字节偏移对齐**：对含全角字符、组合变音符及 Emoji 的输入先按原始序列切出 `[char_start, char_end)` 与 UTF-8 字节边界，再对单个词元做 NFKC 规整与指代改写。
- **批不变性（Batch Invariance）**：单条查询（`batch=1`）与含填充位的多条拼批查询（`batch=N`）在非填充项上的 RRF 得分与引文切片误差 `< 1e-6`。
- **缓存失效键**：`guard_digest = SHA256(engine_revision, acl_epoch, rev_chain_digest, policy_digest)`，任一权限或通函修订推进即自动淘汰旧查询缓存。

## 3. 退化与拦截原因码表

| 原因码 | 触发场景 |
|---|---|
| `CIRCULAR_WINDOW_OVERLAP` | 同船级社且**船型适用范围相交**的两版通函半开生效区间交叠；船型范围互不相交的并行版本互不阻挡 |
| `CIRCULAR_REVISION_CYCLE` | 通函 `superseded_by` 修订链形成有向环 |
| `STALE_ACL_VERSION_CONFLICT` | 提交的 `expected_lock_version` 与库内当前版本不符 |
| `SUCCESSOR_CIRCULAR_NOT_FOUND` | 替代目标通函不存在；拒绝换版且旧版保持原状（不产生悬空替代链接） |
| `SUPERSEDE_SOCIETY_MISMATCH` | 跨船级社替代（旧版与继任者 `society` 不一致） |
| `SUPERSEDE_SCOPE_GAP` | 继任者船型范围未覆盖旧版全部适用船型，存在船型失去唯一依据 |
| `ACL_EMPTY_CANDIDATE_POOL` | 船型或轮机证书权限不足，前置裁剪后可用条款为空 |
| `OBSOLETE_CIRCULAR_CUT` | 通函处于 `SUPERSEDED`/`WITHDRAWN` 或超出生效区间被前置剔除 |
| `EMPTY_RETRIEVAL_HIT` | 合法候选条款均未命中有效检索词元 |
| `STALE_BASIS_CACHE_EVICTED` | ACL 版本或通函修订链更新导致旧依据缓存失效 |

## 4. 通函目录按适用范围收口（Scope Closure）

通函目录的交叠判定与替代校验必须按「船级社 × 船型适用范围」收口，而不是只看时间与船级社：

1. **并行版本互不阻挡**：同一船级社可对不同船型并行发版。仅当两版通函的船型集合相交（`*` 通配与任意船型相交）且半开 UTC 窗在日历时间上真实相交时才报 `CIRCULAR_WINDOW_OVERLAP`；船型集合互不相交的并行版本允许时间窗交叠。
2. **失效旧版不挡同范围新版**：生命周期已闭合（`SUPERSEDED`/`WITHDRAWN`/`REVOKED`/`EXPIRED`）的通函，或生效窗在候选通函开始前已经结束的通函，均不得阻挡同范围新版注册。
3. **继任缩范围即拒绝**：`supersede_circular` 在任何 WAL 写入前完成全部校验（存在性 → 乐观锁 → 同船级社 → 环路 → 船型覆盖）。继任者必须覆盖旧版的全部适用船型，否则抛 `SUPERSEDE_SCOPE_GAP` 且旧版状态、替代链接与 `lock_version` 完全不变；任何校验失败都不得改写旧版（失败保留旧版，无悬空链接）。
4. **替代映射不跨船型**：废止剔除在通告替代通函时会复核继任者船型范围是否仍覆盖当前调用船型；不覆盖则该条剔除记录的 `replacement_circular_id` 为 `null`，不暗示不存在的覆盖。
5. **适用版本解析**：`resolve_applicable_versions(vessel_class, query_ts, society?)` 仅返回在查询时刻处于 ACTIVE、未被替代、半开窗 `[effective_from, effective_until)` 覆盖该时刻且船型范围覆盖调用船型的通函；排障依据单以 `applicable_circular_ids` 显式给出适用版本，并经 `POST /api/circulars/applicable-versions` 暴露。
