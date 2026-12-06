# 系统设计文档 · 远洋船舶安全规范对话检索与权限失效（`maritime_rag_guard`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 核心机制：针对远洋轮机长多轮故障排查对话实施字符与 UTF-8 字节双偏移对齐及跨轮指代消解；通过半开 UTC 生效窗与 SQLite WAL 乐观锁维护船级社通函修订链与船型 ACL 纪元；在任何 BM25 或向量打分之前强制完成船型/证书前置权限裁剪与废止通函剔除，随后执行 RRF 秩融合（对单路原始分倍数缩放不变）、IPS 位置纠偏、Max-shifted LogSumExp 与精确原文字节切片引文校验，最终落账可回放排障依据单。
- 使用者与场景：远洋船舶轮机长与岸基机务合规团队在排查主机、辅机滑油及 LNG 供气系统故障时，需要确保不同船型与轮机证书只命中自身授权且尚未废止的现行船级社规范条文。
- **业务对象与输出**：对象：轮机长多轮故障问询与船级社通函修订链及船型 ACL；结果：权限前置裁剪且零引用废止通函的可溯源排障依据单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 轮机对话规整 (`engine_dialog_norm`) | 对齐多轮全半角/Emoji/组合字符偏移并消解指代 | `POST /api/dialog/normalize` | `src/maritime_rag_guard/engine_dialog_norm/anaphora_normalizer.py` `src/maritime_rag_guard/engine_dialog_norm/contracts.py` `src/maritime_rag_guard/engine_dialog_norm/service.py` | `tests/test_engine_dialog_norm.py` |
| 通函修订索引 (`circular_rev_index`) | 注册通函半开生效窗、检测修订环并执行 CAS 换版 | `POST /api/circulars` | `src/maritime_rag_guard/circular_rev_index/revision_chain.py` `src/maritime_rag_guard/circular_rev_index/contracts.py` `src/maritime_rag_guard/circular_rev_index/service.py` | `tests/test_circular_rev_index.py` |
| 船型权限裁剪 (`vessel_acl_filter`) | 检索打分前置裁剪未授权船型与轮机证书条款 | `POST /api/troubleshoot` | `src/maritime_rag_guard/vessel_acl_filter/acl_pruner.py` `src/maritime_rag_guard/vessel_acl_filter/contracts.py` `src/maritime_rag_guard/vessel_acl_filter/service.py` | `tests/test_vessel_acl_filter.py` |
| 废止通函剔除 (`obsolete_notice_cut`) | 剔除已废止/被替代及超出半开生效窗的失效通函 | `POST /api/circulars/{circular_id}/supersede` | `src/maritime_rag_guard/obsolete_notice_cut/superseded_cutter.py` `src/maritime_rag_guard/obsolete_notice_cut/contracts.py` `src/maritime_rag_guard/obsolete_notice_cut/service.py` | `tests/test_obsolete_notice_cut.py` |
| 混合秩融合检索 (`hull_hybrid_search`) | 执行 RRF 混合检索、IPS 位置纠偏与批不变性排序 | `POST /api/troubleshoot` | `src/maritime_rag_guard/hull_hybrid_search/rrf_retriever.py` `src/maritime_rag_guard/hull_hybrid_search/contracts.py` `src/maritime_rag_guard/hull_hybrid_search/service.py` | `tests/test_hull_hybrid_search.py` |
| 溯源引文校验 (`quote_span_builder`) | 抽取原文 UTF-8/字符精确切片并强断言零废止引用 | `POST /api/troubleshoot` | `src/maritime_rag_guard/quote_span_builder/span_grounder.py` `src/maritime_rag_guard/quote_span_builder/contracts.py` `src/maritime_rag_guard/quote_span_builder/service.py` | `tests/test_quote_span_builder.py` |
| 排障依据台账 (`maritime_qa_ledger`) | 淘汰过期缓存、落盘排障依据单并执行修订回放对比 | `POST /api/sheets/{sheet_id}/replay` | `src/maritime_rag_guard/maritime_qa_ledger/evidence_auditor.py` `src/maritime_rag_guard/maritime_qa_ledger/contracts.py` `src/maritime_rag_guard/maritime_qa_ledger/service.py` | `tests/test_maritime_qa_ledger.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 版本生效时间窗重叠控制 | 同船级社通函半开生效区间交叠；直觉处理易导致：查询边界随机命中新旧两版通函，或不同船型并行版本、已失效旧版互相阻挡 | 半开区间 `[effective_from, effective_until)` 交集校验仅在同船级社且船型适用范围相交时阻断注册；已闭合生命周期或窗口已结束的旧版不阻挡继任；继任船型范围缩窄（`SUPERSEDE_SCOPE_GAP`）与缺失继任（`SUCCESSOR_CIRCULAR_NOT_FOUND`）在写入前拒绝且旧版零改动 | `src/maritime_rag_guard/circular_rev_index/revision_chain.py:79` | `tests/test_circular_rev_index.py::TestCircularRevIndex::test_parallel_release_for_disjoint_vessel_class_is_allowed` 等范围收口用例 |
| 并发更新乐观锁冲突拦截 | 并发换版或陈旧提交覆盖当前 ACL 纪元；直觉处理易导致：后写入无条件覆盖导致权限回退 | SQLite WAL 事务内 CAS 校验 `expected_lock_version`，冲突返回 409 | `src/maritime_rag_guard/core/maritime_wal.py:277` | `tests/test_circular_rev_index.py::TestCircularRevIndex::test_stale_acl_epoch_lock_rejected_without_mutation` |
| 极端得分数值溢出稳定性 | 混合检索相关性对数几率达到 `±500`；直觉处理易导致：直接计算 `exp` 导致 `inf`/`nan` 或全零下溢 | Max-shifted `stable_logsumexp` 与 `stable_softmax` 平移计算 | `src/maritime_rag_guard/hull_hybrid_search/rrf_retriever.py:21` | `tests/test_hull_hybrid_search.py::TestHullHybridSearch::test_extreme_logits_logsumexp_and_softmax_avoid_nan_inf` |
| 空集与零正样本安全评测 | 权限前置裁剪后可用条款为空或零命中查询；直觉处理易导致：检索/指标计算除零抛出异常或越权放行 | 显式返回 `ACL_EMPTY_CANDIDATE_POOL` 与 `EMPTY_RETRIEVAL_HIT` | `src/maritime_rag_guard/vessel_acl_filter/acl_pruner.py:58` | `tests/test_vessel_acl_filter.py::TestVesselAclFilter::test_insufficient_endorsement_triggers_empty_candidate_pool_code` |
| 多字节混排与偏移映射保真 | 全角编号 `Ｎｏ．２`、组合重音符及 Emoji 混排后切回原文错位；直觉处理易导致：先做 NFKC 再切片导致原串与 UTF-8 字节偏移失配 | 原串同步记录 `[char_start, char_end)` 与 UTF-8 字节偏移后再规整 | `src/maritime_rag_guard/engine_dialog_norm/anaphora_normalizer.py:76` | `tests/test_engine_dialog_norm.py::TestEngineDialogNorm::test_emoji_fullwidth_combining_char_and_utf8_offset_alignment` |
| 多路异构分数融合与位置纠偏 | BM25 与余弦原始分直接相加致量纲垄断，且忽略位置偏置；直觉处理易导致：放大 BM25 1000 倍彻底淹没向量路并压低后位条款 | 采用 RRF 倒数秩融合配合 IPS 逆倾向位置加权 | `src/maritime_rag_guard/hull_hybrid_search/rrf_retriever.py:104` | `tests/test_hull_hybrid_search.py::TestHullHybridSearch::test_rrf_rank_fusion_invariant_to_1000x_raw_score_scaling` |
| 单条与拼批推理结果一致性 | 含填充位批查询与单条 `batch=1` 查询排序及引文不一致；直觉处理易导致：填充查询污染池统计或破坏多条批输出 | 批处理严格屏蔽 `is_pad` 槽位并保持单查询独立统计 | `src/maritime_rag_guard/hull_hybrid_search/rrf_retriever.py:264` | `tests/test_hull_hybrid_search.py::TestHullHybridSearch::test_batch_one_vs_padded_batch_invariance` |
| 版本与参数变更缓存自动失效 | 通函替代链成环或 ACL/修订变更后仍复用旧查询缓存；直觉处理易导致：修订追溯死循环且版本切换后继续引用已废止通函 | 修订链环路检测并以 `SHA-256(rev, acl_epoch, chain_digest, policy)` 淘汰旧缓存 | `src/maritime_rag_guard/circular_rev_index/revision_chain.py:84` | `tests/test_circular_rev_index.py::TestCircularRevIndex::test_revision_supersede_cycle_detected_and_blocked` |

## 4. 核心不变式与一致性约束

- 权限与废止不变量：任何未通过 `vessel_acl_filter` 或已被 `obsolete_notice_cut` 剔除的通函绝不进入 BM25/向量检索池，且 `TroubleshootingBasisSheet.citations` 中零废止通函引用。
- 适用范围收口不变量：不同船型的并行通函互不阻挡；已失效旧版不阻挡同范围新版；换版继任者必须覆盖旧版全部适用船型，任何换版失败都保留旧版原状（无悬空替代链接、无船型失去唯一依据）；排障依据单的 `applicable_circular_ids` 即为该船型在查询时刻的全部适用版本。
- 偏移与批不变性不变量：所有引文切片 `raw[char_start:char_end]` 与 UTF-8 字节切片逐字吻合，`batch=1` 与含填充位拼批输出的 RRF 得分误差 `< 1e-6`。

## 5. 运行边界与非目标范围

- 当前内置规范语料涵盖 CCS 与 DNV 典型辅机滑油与 LNG 压缩机密封条款，其余船级社完整 PDF 规范全文需通过通函注册接口分批导入。
