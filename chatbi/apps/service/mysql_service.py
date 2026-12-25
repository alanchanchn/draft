
"""
MySQL 数据库服务
统一封装数据库连接和执行操作
"""

from typing import Optional, List, Dict, Any, Tuple
import pymysql
from pymysql import Error

from .db_config import DatabaseConfig


class MySQLService:
    """MySQL 数据库服务"""

    def __init__(self, config: DatabaseConfig, database: Optional[str] = None):
        """
        初始化 MySQL 服务

        Args:
            config: 数据库配置
            database: 数据库名称（可选）
        """
        self.config = config
        self.database = database or config.default_database
        self.connection = None
        self.cursor = None

    def connect(self) -> None:
        """连接数据库（幂等：已连接时直接返回）"""
        if self.connection is not None:
            return

        conn_config = self.config.to_dict()
        conn_config.setdefault("connect_timeout", 5)
        conn_config.setdefault("read_timeout", 30)
        conn_config.setdefault("autocommit", True)

        if self.database:
            conn_config["database"] = self.database

        try:
            self.connection = pymysql.connect(**conn_config)
            self.cursor = self.connection.cursor()
        except Error as e:
            # 连接失败时清理半开状态，避免下次 connect() 误判为已连接
            self.connection = None
            self.cursor = None
            raise RuntimeError(f"数据库连接失败: {e}")

    def close(self) -> None:
        """
        关闭连接。

        使用嵌套 try/finally 确保：
        - cursor.close() 抛异常时，connection 仍会被关闭；
        - connection.close() 抛异常时，属性仍会被置 None，避免残留半开连接。
        """
        try:
            if self.cursor:
                self.cursor.close()
        finally:
            self.cursor = None
            try:
                if self.connection:
                    self.connection.close()
            finally:
                self.connection = None

    def ping(self, reconnect: bool = True) -> bool:
        """
        检查连接是否有效。

        注意：当 connection 为 None 且 reconnect=True 时，会尝试建立连接，
        但按原有语义仍返回 False。如需"重连并返回 True"，请调用方在 ping()
        之后再次检查 self.connection。
        """
        if self.connection is None:
            if reconnect:
                self.connect()
            return False
        try:
            self.connection.ping(reconnect)
            return True
        except Error:
            return False

    def execute(self, sql: str) -> int:
        """
        执行 SQL（写操作，生产入口不应暴露给 Text2SQL 流程）

        Returns:
            int: 影响的行数
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql)
            self.connection.commit()
            return self.cursor.rowcount
        except Error as e:
            self.connection.rollback()
            raise RuntimeError(f"SQL 执行失败: {e}")

    def fetch_all(self, sql: str) -> List[Tuple]:
        """
        执行查询并返回所有结果。

        注意：本方法不加 LIMIT，调用方需自行限制行数。

        Returns:
            List[Tuple]: 查询结果
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql)
            return self.cursor.fetchall()
        except Error as e:
            raise RuntimeError(f"查询失败: {e}")

    def fetch_one(self, sql: str) -> Optional[Tuple]:
        """
        执行查询并返回一条结果

        Returns:
            Optional[Tuple]: 查询结果
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql)
            return self.cursor.fetchone()
        except Error as e:
            raise RuntimeError(f"查询失败: {e}")

    def execute_explain(self, sql: str) -> List[Tuple]:
        """
        执行 EXPLAIN 验证 SQL

        Returns:
            List[Tuple]: EXPLAIN 结果
        """
        explain_sql = f"EXPLAIN {sql.rstrip(';')}"
        return self.fetch_all(explain_sql)

    def get_tables(self, db_name: Optional[str] = None) -> List[str]:
        """
        获取数据库中的表列表

        Args:
            db_name: 数据库名称，默认使用当前数据库

        Returns:
            List[str]: 表名列表
        """
        target_db = db_name or self.database
        if not target_db:
            raise ValueError("未指定数据库名称")

        sql = """
            SELECT TABLE_NAME
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = %s
            ORDER BY TABLE_NAME
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql, (target_db,))
            return [row[0] for row in self.cursor.fetchall()]
        except Error as e:
            raise RuntimeError(f"获取表列表失败: {e}")

    def get_columns(self, table_name: str,
                    db_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        获取表的字段信息

        Args:
            table_name: 表名
            db_name: 数据库名称，默认使用当前数据库

        Returns:
            List[Dict]: 字段信息列表
        """
        target_db = db_name or self.database
        if not target_db:
            raise ValueError("未指定数据库名称")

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
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql, (target_db, table_name))
            columns = self.cursor.fetchall()
            return [
                {
                    "name": col[0],
                    "type": col[1],
                    "nullable": col[2],
                    "key": col[3],
                    "comment": col[4]
                }
                for col in columns
            ]
        except Error as e:
            raise RuntimeError(f"获取字段信息失败: {e}")

    def __enter__(self):
        """上下文管理器入口"""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """上下文管理器出口"""
        self.close()