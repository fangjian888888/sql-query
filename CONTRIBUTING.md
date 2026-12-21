# 贡献指南

感谢你对 sql-query 的关注！

## 开发环境

1. 安装依赖：`pip3 install -r requirements.txt`
2. 配置 MySQL + oMLX（见 [DEPLOYMENT.md](./DEPLOYMENT.md)）
3. 启动服务：`python3 -m uvicorn src.web_main:app --port 8032`

## 项目结构

见 [README.md](./README.md) 目录结构。

核心模块：
- `src/sql_generation.py` —— SQL 生成（知识驱动 + 多步推理 + 洞察）
- `src/knowledge_retrieval.py` —— 知识检索（精确匹配 + 向量相似度 + 表选择）
- `src/intent_understanding.py` —— 意图理解层（意图识别 + 可回答性）
- `src/monitoring.py` —— 主动监控（A2）
- `src/actions.py` —— 行动触发（A5）
- `src/web_main.py` —— FastAPI 主服务

## 贡献流程

1. Fork 仓库
2. 创建分支：`git checkout -b feature/your-feature`
3. 提交改动：`git commit -m 'Add some feature'`
4. 推送：`git push origin feature/your-feature`
5. 提交 Pull Request

## 编码规范

- **Python**：PEP 8
- **注释**：中文注释（项目约定）
- **测试**：新功能应附测试
- **口径一致性**：新增口径/样例时，确保 calibers.yaml + samples.json + eval_set.json 口径一致（见评测集设计经验）

## 运行测试

```bash
# 跑固定练习集评测（结果以本次报告为准，不代表生产准确率）
python3 tests/run_eval.py

# 一键演示
bash demo.sh
```

## 报告问题

提交 Issue 时请包含：
- 复现步骤
- 期望行为
- 实际行为
- 环境信息（Python 版本 / MySQL 版本 / oMLX 版本）

## 评测集扩充指南

新增评测 case 时：
1. 在 `tests/eval_set.json` 添加 `{id, question, golden_sql, category, explanation}`
2. **golden SQL 必须匹配模型生成习惯**（写法差异 + 字段差异会导致"语义等价但结果不同"误判）
3. 跑 `python3 tests/run_eval.py` 验证准确率

## 开源协议

MIT License（见 [LICENSE](./LICENSE)）
