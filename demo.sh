#!/bin/bash
# sql-query 一键演示脚本
# 用法：bash demo.sh

set -e

DIR="$(cd "$(dirname "$0")" && pwd)"

echo "=== sql-query Agentic Analytics 演示 ==="
echo ""

# 1. 检查依赖
echo "[1/5] 检查依赖..."
python3 -c "import pymysql, requests, fastapi, uvicorn, yaml, chromadb" 2>/dev/null || {
    echo "❌ 缺少依赖，运行: pip3 install -r requirements.txt"
    exit 1
}
echo "✅ 依赖 OK"

# 2. 检查 MySQL
echo "[2/5] 检查 MySQL..."
python3 -c "
import pymysql
conn = pymysql.connect(host='localhost', port=3307, user='root', password='password', database='smart_query')
conn.close()
print('✅ MySQL OK')
" 2>/dev/null || {
    echo "❌ MySQL 连接失败（检查 localhost:3307）"
    exit 1
}

# 3. 检查 oMLX
echo "[3/5] 检查 oMLX..."
curl -s http://127.0.0.1:8099/v1/models > /dev/null 2>&1 && echo "✅ oMLX OK" || {
    echo "❌ oMLX 连接失败（检查 127.0.0.1:8099）"
    exit 1
}

# 4. 灌入知识库
echo "[4/5] 灌入知识库（样例 + 表）..."
python3 -c "
from src.config import load_config
from src.vector_store import ingest_samples, ingest_tables
config = load_config()
n1 = ingest_samples(config)
n2 = ingest_tables(config)
print(f'✅ 灌入 {n1} 条样例、{n2} 张表')
" 2>/dev/null

# 5. 启动服务（统一走 main.sh，与 deepq 项目用法一致）
echo "[5/5] 启动服务..."
"$DIR/main.sh" restart
sleep 2

# 6. 验证
echo ""
echo "=== 验证部署 ==="
curl -s http://localhost:8032/health && echo ""
echo ""
echo "✅ 演示就绪！"
echo "   主界面:     http://localhost:8032"
echo "   Canvas:     http://localhost:8032/canvas"
echo ""
echo "=== 演示问题 ==="
echo "   1. 总销售额是多少        （基础查询 + 口径展示）"
echo "   2. 那各门店的呢？        （F9 多轮追问，继承上轮指标）"
echo "   3. 对比华北和华东的销售额 （A1 多步推理，分解 2 步）"
echo "   4. 今天天气怎么样        （意图理解：换说法提示）"
echo "   5. 打开 /canvas → ✨ AI 生成仪表盘 （A3）"
echo "   6. 查询所有客户的姓名和手机号 （F6 列级脱敏，选 business 角色）"
