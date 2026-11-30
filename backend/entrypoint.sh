#!/usr/bin/env bash
set -e

# 等待 PostgreSQL 就绪
echo "等待数据库 ${DATABASE_URL} ..."
python - <<'PY'
import os, time, psycopg
url = os.environ["DATABASE_URL"]
for i in range(60):
    try:
        psycopg.connect(url, connect_timeout=2).close()
        print("数据库已就绪")
        break
    except Exception as e:
        print(f"  未就绪({i}): {e}")
        time.sleep(1)
else:
    raise SystemExit("数据库连接超时")
PY

# 建表并写入演示数据（幂等）
python -m app.seed

# 启动 API（含 /docs Swagger UI）
exec uvicorn app.main:app --host 0.0.0.0 --port 8000
