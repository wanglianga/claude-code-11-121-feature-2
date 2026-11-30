import os

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/ccdev",
)
HOLD_MINUTES = int(os.getenv("HOLD_MINUTES", "5"))

# 离线检票终端本地数据目录（SQLite 票包/已用记录/异常队列 + 模拟签发端密钥）
OFFLINE_DATA_DIR = os.getenv(
    "OFFLINE_DATA_DIR",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "offline_data"),
)
# 票包默认有效期（分钟）
PACKAGE_TTL_MINUTES = int(os.getenv("PACKAGE_TTL_MINUTES", "120"))
