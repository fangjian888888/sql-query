"""sql-query 智能问数核心包。

模块划分（对应 PLAN.md 阶段）：
- config:            配置加载（阶段 1.1）
- sql_generation:    SQL 生成（阶段 1.2）
- execution:         执行校验 + 自纠错（阶段 1.3 / 2.1）
- presentation:      结果呈现：表格/图表/口径展示（阶段 1.3 / 2.2 / 2.3）
- knowledge_retrieval: 知识检索编排（阶段 3 接 graphiti）
"""
