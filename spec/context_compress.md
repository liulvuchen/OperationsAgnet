# context_compress -- Context Tier C0–C3 规格

> 与意图漏斗 L0–L3 **命名无关**。本规格描述会话上下文压缩（方案一）。  
> 实现：[`agent/context_compress.py`](../agent/context_compress.py)；配置：`config/config.toml` → `[context_compress]`；提示词：`config/prompt.yaml` → `context_compress`。  
> 架构备忘：[`4层上下文压缩架构.md`](../4层上下文压缩架构.md)。

## 1. 目标

降低主 Agent 多轮 Token 消耗：分层压缩会话上下文，压缩不阻塞业务子任务（RAG/SQL/agentic），并与 MEMORY / history / Dream 联动。

## 2. 分层（C0–C3）

| 档 | 硬阈值 (fill%) | 行为 | 兜底压缩率（相对可压缩区） |
| --- | --- | --- | --- |
| C0 / L0 | 始终 | 钉住：任务、DialogueState、证据指针、近 1–2 轮、`facts_pin` | 不压缩 |
| C1 / L1 | ≥40% | 规则删低信息；Emergency 仅规则 L1+截断 cold | 45% |
| C2 / L2 | ≥60% | 先 `facts_pin`，再 SubAgent 摘要叙事 cold | 85% |
| C3 / L3 | ≥80% | 写入独立 `session_memory`；两段召回 | 95% |

自判压缩率若与兜底偏差 > `deviation_max`，强制按兜底执行。

## 3. 检测门闩（先意图、后边界）

边界检测（规则优先；模糊时 `boundary_model`=qwen-turbo）**仅当**：

1. fill 达对应硬阈值，或  
2. ACM `compress_context` 过门禁并已排队  

**禁止**每轮/无意图时跑边界检测。

## 4. ACM 门禁

| 键 | 默认 | 含义 |
| --- | --- | --- |
| `acm_cooldown_sec` | 120 | 两次 ACM 执行最小间隔 |
| `acm_same_tier_require_topic_change` | true | 同档未换话题拒绝 |
| `min_fill_for_acm` | 0.28 | 低于此 fill 主动 ACM 拒绝 |
| `acm_low_fill_policy` | `reject` | 低 fill 策略 |

`topic_changed` 仅用确定性信号（DialogueState / 意图类型），默认 false。升档不要求换话题。

工具 `compress_context`：过门禁 → 立即 ack 排队；真正压缩在 compress Worker（独立域，不占主 tool batch）。

## 5. 双缓冲与 commit

- `committed_snapshot`：主回合唯读  
- `pending_snapshot`：仅 Worker 写  
- `context_epoch` 单调递增  
- Commit 仅在安全断点或回合间隙（`commit_only_on_breakpoint=true`）

## 6. Emergency Compact

入队后若 `hang_max_sec` 超时或触及下一硬阈值：规则 L1 + 截断最旧 cold，**禁止** L2/边界 LLM，直接 commit。

## 7. L3 召回门禁与两段协议

工具 `recall_unloaded_memory`：

1. 段1：语义检索（`recall_topk` / `recall_max_tokens` / `recall_min_score` / `recall_block_after_unload_sec`）  
2. 段1 空且有回溯线索 → 段2：按 `turn_range` 定点读 `history.jsonl`（仍限 token，禁全量）

## 8. Dream / idle 分工

`dream_respects_context_epoch=true`：Dream/idle 不摘要直播 `committed` 窗口；只消费 `dream_candidate` 或早于 epoch 的冷归档。

## 9. 配置键一览 `[context_compress]`

见实现默认值与 [`4层上下文压缩架构.md`](../4层上下文压缩架构.md)。

## 10. 冲突优先级

1. L0 / facts_pin 永不删  
2. Emergency > 挂起等待  
3. 兜底压缩率 > Agent 自判（偏差过大时）  
4. 硬阈值触发不受 `min_fill_for_acm` 限制  
5. 意图漏斗 L0–L3 与本 C0–C3 独立  

## 11. 变更记录

| 日期 | 说明 |
| --- | --- |
| 2026-08-05 | 初版：方案一 C0–C3 + ACM/L3 门禁 + 风险1–6 解法并入主线 |
