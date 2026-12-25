# -*- coding: utf-8 -*-
"""维度值来源的数据库实体解析。

Resolver 在问题已经命中某个维度后，才会调用本模块按 ``value_source``
读取候选名称。数据库访问是只读的，且连接失败、驱动缺失或查询异常都会
降级为空列表，不影响语义提示的其他部分。
"""

from __future__ import annotations

import importlib.util
import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple


logger = logging.getLogger(__name__)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class EntityValueProvider:
    """实体值提供者接口。

    返回 ``[(id, name), ...]``。测试或外部系统可以注入自己的实现，
    Resolver 不依赖具体的数据库驱动。
    """

    def fetch(
        self,
        *,
        table: str,
        id_field: str,
        name_field: str,
        where: Optional[str] = None,
        database: Optional[str] = None,
        db_config_name: Optional[str] = None,
    ) -> List[Tuple[Any, Any]]:
        raise NotImplementedError


class DatabaseEntityValueProvider(EntityValueProvider):
    """通过现有 DatabaseConfigManager 与 MySQLService 读取维度值。

    同一个 value_source 的候选值按 TTL 缓存在进程内。查询只投影
    ``id_field`` 与 ``name_field``，不读其他列，也不写数据库。
    """

    def __init__(
        self,
        ttl_seconds: int = 300,
        limit: int = 2000,
        config_manager: Any = None,
    ):
        self.ttl_seconds = ttl_seconds
        self.limit = limit
        self._config_manager = config_manager
        self._cache: Dict[Tuple[Any, ...], Tuple[float, List[Tuple[Any, Any]]]] = {}
        self._lock = threading.Lock()
        self._driver_missing_logged = False

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def _get_config_manager(self):
        if self._config_manager is not None:
            return self._config_manager
        from apps.service.db_config import DatabaseConfigManager

        return DatabaseConfigManager()

    @staticmethod
    def _validate_identifiers(items: Dict[str, Optional[str]]) -> None:
        for label, value in items.items():
            if value is None:
                continue
            if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
                raise ValueError("非法的实体查询标识符 %s=%r" % (label, value))

    def fetch(
        self,
        *,
        table: str,
        id_field: str,
        name_field: str,
        where: Optional[str] = None,
        database: Optional[str] = None,
        db_config_name: Optional[str] = None,
    ) -> List[Tuple[Any, Any]]:
        self._validate_identifiers(
            {
                "table": table,
                "id_field": id_field,
                "name_field": name_field,
                "database": database,
            }
        )

        if importlib.util.find_spec("pymysql") is None:
            if not self._driver_missing_logged:
                logger.warning("[semantic] 未安装 pymysql，实体值数据库解析已跳过")
                self._driver_missing_logged = True
            return []

        key = (
            database or "",
            table,
            id_field,
            name_field,
            str(where or ""),
            db_config_name or "",
        )
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None and now - cached[0] < self.ttl_seconds:
                return list(cached[1])

        try:
            from apps.service.mysql_service import MySQLService

            manager = self._get_config_manager()
            config_name = db_config_name or manager.get_default_name()
            config = manager.get_config(config_name)
            if config is None:
                logger.warning("[semantic] 数据库配置不存在: %s", config_name)
                return []

            target_database = database
            if not target_database:
                databases = config.databases
                target_database = databases[0] if databases else None

            service = MySQLService(config=config, database=target_database)
            try:
                service.connect()
                sql = "SELECT `%s`, `%s` FROM `%s`" % (id_field, name_field, table)
                if where and str(where).strip():
                    # where 来自受控的本地 YAML，不接受用户直接输入。
                    sql += " WHERE " + str(where).strip()
                sql += " LIMIT " + str(int(self.limit))
                service.cursor.execute(sql)
                rows = service.cursor.fetchall() or []
            finally:
                service.close()

            result = [
                (row[0], row[1])
                for row in rows
                if len(row) >= 2 and row[0] is not None and row[1] is not None
            ]
            with self._lock:
                self._cache[key] = (time.monotonic(), list(result))
            return result
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[semantic] 实体值查询失败，后续解析跳过 %s.%s: %s",
                table,
                name_field,
                exc,
            )
            return []


_provider: Optional[EntityValueProvider] = None
_provider_lock = threading.Lock()


def get_entity_value_provider() -> EntityValueProvider:
    global _provider
    if _provider is None:
        with _provider_lock:
            if _provider is None:
                _provider = DatabaseEntityValueProvider()
    return _provider


__all__ = [
    "EntityValueProvider",
    "DatabaseEntityValueProvider",
    "get_entity_value_provider",
]