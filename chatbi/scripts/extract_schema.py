
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ChatBI Schema Extractor

作用：从 MySQL information_schema 提取元数据，生成 ChatBI Schema Knowledge Base。
输出：由 config.paths.SCHEMA_FILE 指定的 Schema 文件。

安全：连接信息从环境变量读取，不在代码中硬编码密码。
"""

import json
import os

import pymysql

from config.paths import SCHEMA_DIR, SCHEMA_FILE


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少环境变量：{name}")
    return value


MYSQL_CONFIG = {
    "host": _required_env("CHATBI_MYSQL_HOST"),
    "port": int(os.getenv("CHATBI_MYSQL_PORT", "3306")),
    "user": _required_env("CHATBI_MYSQL_USER"),
    "password": _required_env("CHATBI_MYSQL_PASSWORD"),
    "charset": "utf8mb4",
}

# 需要采集的数据库，从环境变量读取，逗号分隔
DATABASES = [
    db.strip()
    for db in os.getenv("CHATBI_MYSQL_DATABASES", "").split(",")
    if db.strip()
]


def get_tables(cursor, db_name):
    sql = """
        SELECT
            TABLE_NAME,
            IFNULL(TABLE_COMMENT, '')
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = %s
          AND TABLE_TYPE = 'BASE TABLE'
        ORDER BY TABLE_NAME
    """
    cursor.execute(sql, (db_name,))
    return cursor.fetchall()


def get_columns(cursor, db_name, table_name):
    sql = """
        SELECT
            COLUMN_NAME,
            COLUMN_TYPE,
            IS_NULLABLE,
            COLUMN_KEY,
            IFNULL(COLUMN_COMMENT, '')
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = %s
          AND TABLE_NAME = %s
        ORDER BY ORDINAL_POSITION
    """
    cursor.execute(sql, (db_name, table_name))
    return cursor.fetchall()


def build_schema():
    if not DATABASES:
        raise RuntimeError("CHATBI_MYSQL_DATABASES 为空，请配置需要采集的库名")

    conn = pymysql.connect(**MYSQL_CONFIG)
    result = []

    try:
        with conn.cursor() as cursor:
            for db_name in DATABASES:
                tables = get_tables(cursor, db_name)
                print(f"[{db_name}] 表数量：{len(tables)}")

                for table in tables:
                    table_name = table[0]
                    table_comment = table[1]

                    columns = get_columns(cursor, db_name, table_name)

                    item = {
                        "database": db_name,
                        "table": table_name,
                        "table_comment": table_comment,
                        "columns": [],
                    }

                    for col in columns:
                        item["columns"].append({
                            "name": col[0],
                            "type": col[1],
                            "nullable": col[2],
                            "key": col[3],
                            "comment": col[4],
                        })

                    result.append(item)
    finally:
        conn.close()

    # 创建 Schema 输出目录
    SCHEMA_DIR.mkdir(parents=True, exist_ok=True)

    # 写入 Schema 文件
    with SCHEMA_FILE.open("w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"Export Success: {SCHEMA_FILE}")
    print(f"Total Tables: {len(result)}")


if __name__ == "__main__":
    build_schema()
