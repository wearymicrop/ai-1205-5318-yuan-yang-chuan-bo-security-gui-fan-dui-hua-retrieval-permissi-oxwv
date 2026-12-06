# 架构与核心设计 · maritime_rag_guard — 远洋船舶安全规范对话检索与船级权限版本失效引擎

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：针对远洋轮机长多轮故障排查对话实施字符与 UTF-8 字节双偏移对齐及跨轮指代消解；通过半开 UTC 生效窗与 SQLite WAL 乐观锁维护船级社通函修订链与船型 ACL 纪元；在任何 BM25 或向量打分之前强制完成船型/证书前置权限裁剪与废止通函剔除，随后执行 RRF 秩融合（对单路原始分倍数缩放不变）、IPS 位置纠偏、Max-shifted LogSumExp 与精确原文字节切片引文校验，最终落账可回放排障依据单。
- **业务场景**：远洋船舶轮机长与岸基机务合规团队在排查主机、辅机滑油及 LNG 供气系统故障时，需要确保不同船型与轮机证书只命中自身授权且尚未废止的现行船级社规范条文。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| 轮机对话规整 (`engine_dialog_norm`) | 对齐多轮全半角/Emoji/组合字符偏移并消解指代 | `src/maritime_rag_guard/engine_dialog_norm/anaphora_normalizer.py` `src/maritime_rag_guard/engine_dialog_norm/contracts.py` `src/maritime_rag_guard/engine_dialog_norm/service.py` | `tests/test_engine_dialog_norm.py` |
| 通函修订索引 (`circular_rev_index`) | 注册通函半开生效窗、检测修订环并执行 CAS 换版 | `src/maritime_rag_guard/circular_rev_index/revision_chain.py` `src/maritime_rag_guard/circular_rev_index/contracts.py` `src/maritime_rag_guard/circular_rev_index/service.py` | `tests/test_circular_rev_index.py` |
| 船型权限裁剪 (`vessel_acl_filter`) | 检索打分前置裁剪未授权船型与轮机证书条款 | `src/maritime_rag_guard/vessel_acl_filter/acl_pruner.py` `src/maritime_rag_guard/vessel_acl_filter/contracts.py` `src/maritime_rag_guard/vessel_acl_filter/service.py` | `tests/test_vessel_acl_filter.py` |
| 废止通函剔除 (`obsolete_notice_cut`) | 剔除已废止/被替代及超出半开生效窗的失效通函 | `src/maritime_rag_guard/obsolete_notice_cut/superseded_cutter.py` `src/maritime_rag_guard/obsolete_notice_cut/contracts.py` `src/maritime_rag_guard/obsolete_notice_cut/service.py` | `tests/test_obsolete_notice_cut.py` |
| 混合秩融合检索 (`hull_hybrid_search`) | 执行 RRF 混合检索、IPS 位置纠偏与批不变性排序 | `src/maritime_rag_guard/hull_hybrid_search/rrf_retriever.py` `src/maritime_rag_guard/hull_hybrid_search/contracts.py` `src/maritime_rag_guard/hull_hybrid_search/service.py` | `tests/test_hull_hybrid_search.py` |
| 溯源引文校验 (`quote_span_builder`) | 抽取原文 UTF-8/字符精确切片并强断言零废止引用 | `src/maritime_rag_guard/quote_span_builder/span_grounder.py` `src/maritime_rag_guard/quote_span_builder/contracts.py` `src/maritime_rag_guard/quote_span_builder/service.py` | `tests/test_quote_span_builder.py` |
| 排障依据台账 (`maritime_qa_ledger`) | 淘汰过期缓存、落盘排障依据单并执行修订回放对比 | `src/maritime_rag_guard/maritime_qa_ledger/evidence_auditor.py` `src/maritime_rag_guard/maritime_qa_ledger/contracts.py` `src/maritime_rag_guard/maritime_qa_ledger/service.py` | `tests/test_maritime_qa_ledger.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 同船级社且船型范围相交的通函半开生效区间交叠：按「船级社 × 船型适用范围」收口的半开区间 `[effective_from, effective_until)` 交集校验并阻断；船型互不相交的并行版本与已失效旧版不阻挡新版 | `src/maritime_rag_guard/circular_rev_index/revision_chain.py` (`detect_circular_window_overlap`) | `tests/test_circular_rev_index.py::TestCircularRevIndex::test_parallel_release_for_disjoint_vessel_class_is_allowed` |
| INV-02 | 并发换版或陈旧提交覆盖当前 ACL 纪元：SQLite WAL 事务内 CAS 校验 `expected_lock_version`，冲突返回 409 | `src/maritime_rag_guard/core/maritime_wal.py:277` | `tests/test_circular_rev_index.py::TestCircularRevIndex::test_stale_acl_epoch_lock_rejected_without_mutation` |
| INV-03 | 混合检索相关性对数几率达到 `±500`：Max-shifted `stable_logsumexp` 与 `stable_softmax` 平移计算 | `src/maritime_rag_guard/hull_hybrid_search/rrf_retriever.py:21` | `tests/test_hull_hybrid_search.py::TestHullHybridSearch::test_extreme_logits_logsumexp_and_softmax_avoid_nan_inf` |
| INV-04 | 权限前置裁剪后可用条款为空或零命中查询：显式返回 `ACL_EMPTY_CANDIDATE_POOL` 与 `EMPTY_RETRIEVAL_HIT` | `src/maritime_rag_guard/vessel_acl_filter/acl_pruner.py:58` | `tests/test_vessel_acl_filter.py::TestVesselAclFilter::test_insufficient_endorsement_triggers_empty_candidate_pool_code` |
| INV-05 | 全角编号 `Ｎｏ．２`、组合重音符及 Emoji 混排后切回原文错位：原串同步记录 `[char_start, char_end)` 与 UTF-8 字节偏移后再规整 | `src/maritime_rag_guard/engine_dialog_norm/anaphora_normalizer.py:76` | `tests/test_engine_dialog_norm.py::TestEngineDialogNorm::test_emoji_fullwidth_combining_char_and_utf8_offset_alignment` |
| INV-06 | BM25 与余弦原始分直接相加致量纲垄断，且忽略位置偏置：采用 RRF 倒数秩融合配合 IPS 逆倾向位置加权 | `src/maritime_rag_guard/hull_hybrid_search/rrf_retriever.py:104` | `tests/test_hull_hybrid_search.py::TestHullHybridSearch::test_rrf_rank_fusion_invariant_to_1000x_raw_score_scaling` |
| INV-07 | 含填充位批查询与单条 `batch=1` 查询排序及引文不一致：批处理严格屏蔽 `is_pad` 槽位并保持单查询独立统计 | `src/maritime_rag_guard/hull_hybrid_search/rrf_retriever.py:264` | `tests/test_hull_hybrid_search.py::TestHullHybridSearch::test_batch_one_vs_padded_batch_invariance` |
| INV-08 | 通函替代链成环或 ACL/修订变更后仍复用旧查询缓存：修订链环路检测并以 `SHA-256(rev, acl_epoch, chain_digest, policy)` 淘汰旧缓存 | `src/maritime_rag_guard/circular_rev_index/revision_chain.py` (`detect_supersede_cycle`) | `tests/test_circular_rev_index.py::TestCircularRevIndex::test_revision_supersede_cycle_detected_and_blocked` |
| INV-09 | 继任缩船型范围致原覆盖船型失去唯一依据、或替代乱序产生悬空链接：换版前完整校验存在性/乐观锁/同船级社/环路/船型覆盖，失败零写入并保留旧版；适用版本经 `resolve_applicable_versions` 与 `POST /api/circulars/applicable-versions` 输出 | `src/maritime_rag_guard/circular_rev_index/service.py` (`supersede_circular` / `resolve_applicable_versions`) | `tests/test_circular_rev_index.py::TestCircularRevIndex::test_narrowed_successor_scope_rejected_without_mutating_old` |
