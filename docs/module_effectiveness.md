# 智能模块实效报告（2026-12-29）

数据源：`data/operations.sqlite3`（audit_store.records + RecordStore.state_records）

## 结论：链路已通，VQR 缺"读"半边（本次已补）

| 模块 | 数据量 | 实效 | 状态 |
|------|-------|------|------|
| 技能库（skill） | 403 条（approved 174 / candidate 175 / legacy 54） | 3 条 legacy 技能有 use_count（单测刷的）；approved 生产复用 0 次 | 链路已接线（审计修复 Step 1.5），真实命中待流量 |
| VQR（verified_query） | 53 条（approved 51） | **use_count 全 0**——只有存/审，没有检索函数，approved 永不被消费 | **本次修复**：新增 `find_vqr` + ask 主链短路复用 |
| 用户反馈（feedback） | 145 条（全 like） | 80% 是单测写入的垃圾数据（sql="SELECT 1"），真实点赞少量 | 候选沉淀正常（candidate 175 条） |
| 推理轨迹（trace） | 619 条 | /admin/trace 可查看 | 正常 |
| request_trace | 657 条 | 失败率 0.9%（6 条）、缓存命中 5.7%、跨库占 21% | 正常 |

## 本次修复：VQR 精确复用闭环

- `verified_query_store.find_vqr(question)`：规范化问题（去标点/空白/大小写）精确匹配 approved VQR，持锁递增 use_count。
- `sql_generation.generate_sql_with_knowledge`：检索与 LLM 之前先查 VQR，**命中直接返回已验证 SQL**（跳过全部生成开销；这也是 VQR 的设计本意）。
- 测试：`tests/unit/test_vqr_reuse.py`（匹配/递增/状态过滤/短路）。

## 保留决策

模块**不删**：闭环设计合理（反馈→候选→人工审核→复用），admin 有审核界面；
VQR 命中路径能省 LLM 调用成本。30 天后复查：若 `use_count>0` 的 approved 技能
仍然为 0 且 VQR 命中为 0，再考虑移除技能模块（保留 VQR——它有直接成本收益）。

## 已知噪音

`state_records` 里约 145 条 feedback / 大量低质 skill 候选来自单测污染
（单测未隔离共享 RecordStore）。可用 SQL 清理：
```sql
DELETE FROM state_records WHERE kind='feedback' AND data LIKE '%"sql": "SELECT 1"%';
```
