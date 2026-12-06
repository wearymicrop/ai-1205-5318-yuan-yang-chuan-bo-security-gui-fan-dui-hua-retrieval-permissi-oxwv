> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# maritime_rag_guard — 远洋船舶安全规范对话检索与船级权限版本失效引擎

面向远洋轮机长故障排查与船级社合规审计的纯 Python 3.11 标准库后端服务：对包含全角编号、中英混排及多轮指代（`它`、`该泵`、`上述通函`）的轮机排障对话进行字符偏移对齐与指代消解；基于 SQLite WAL 与半开 UTC 时间窗维护船级社通函修订链与船型/证书权限版本；在任何 BM25 或向量打分之前执行前置船型 ACL 裁剪与废止通函剔除，结合倒数秩融合（RRF）混合检索、可溯源原文切片校验与排障依据单落账，确保废止通函零引用与越权条款零曝光。

## 模块结构

- `src/maritime_rag_guard/core/maritime_wal.py`：SQLite WAL 事务存储、通函修订表、ACL 版本状态与排障依据台账
- `src/maritime_rag_guard/engine_dialog_norm/`：多轮轮机对话全半角/UTF-8 原串偏移对齐与指代消解扩展
- `src/maritime_rag_guard/circular_rev_index/`：船级社通函修订链、半开 UTC 生效窗交叠检测、环路检验与乐观锁换版
- `src/maritime_rag_guard/vessel_acl_filter/`：打分前置的船型与轮机证书权限裁剪及空候选池保护
- `src/maritime_rag_guard/obsolete_notice_cut/`：废止/被替代/过期通函剔除与替代通函追溯映射
- `src/maritime_rag_guard/hull_hybrid_search/`：RRF 混合检索、位置偏置 IPS 纠偏、极值稳定 LogSumExp 与批不变性检索
- `src/maritime_rag_guard/quote_span_builder/`：原文字节/字符精确 `[start, end)` 引文校验与零废止通函强断言
- `src/maritime_rag_guard/maritime_qa_ledger/`：可溯源排障依据单组装、WAL 落账与通函修订升级回放对比
- `src/maritime_rag_guard/cli.py`：`demo`、`degraded`、`troubleshoot`、`replay` 命令行接口
- `src/maritime_rag_guard/server.py`：`ThreadingHTTPServer` 多路由 JSON HTTP 服务（端口 `18418`）

## 快速运行

```bash
# 运行全部单元测试（Python 3.11 纯标准库）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行标准演示与越权/废止退化场景 CLI
PYTHONPATH=src python3 -m maritime_rag_guard.cli demo
PYTHONPATH=src python3 -m maritime_rag_guard.cli degraded

# 启动 HTTP 服务
PYTHONPATH=src python3 -m maritime_rag_guard.server --host 127.0.0.1 --port 18418
```
