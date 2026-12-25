"""
数据库配置管理，支持同一个ip多个数据库以及多个ip的数据库
"""

from dotenv import load_dotenv
from config.paths import ENV_FILE

load_dotenv(str(ENV_FILE), override=True)

import os
from typing import Dict, Any, Optional, List
from dataclasses import dataclass


@dataclass
class DatabaseConfig:
    """单数据库实例配置."""
    host: str
    port: int = 3306
    user: str = ""
    password: str = ""
    charset: str = "utf8mb4"
    default_database: Optional[str] = None
    name: Optional[str] = None

    @property
    def databases(self) -> List[str]:
        """DB_NAME_x 按逗号拆成库列表，如 'smp,bfpms_prod' → ['smp','bfpms_prod']"""
        if not self.default_database:
            return []
        return [x.strip() for x in self.default_database.split(",") if x.strip()]

    @property
    def entry_database(self) -> Optional[str]:
        """连库时用的入口库（第一个）"""
        dbs = self.databases
        return dbs[0] if dbs else None

    def to_dict(self, database: Optional[str] = None) -> Dict[str, Any]:
        """不传 database 时用入口库（第一个库）"""
        config = {
            "host": self.host, "port": self.port, "user": self.user,
            "password": self.password, "charset": self.charset
        }
        db = database if database is not None else self.entry_database
        if db:
            config["database"] = db
        return config


class DatabaseConfigManager:
    """数据库配置管理."""

    _instance = None
    _configs: Dict[str, DatabaseConfig] = {}
    _default_name: Optional[str] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._load_from_env()
        return cls._instance

    def _load_from_env(self):
        """从环境变量中加载数据库配置."""
        configs = {}
        default_name = None

        host_keys = [k for k in os.environ.keys() if k.startswith("DB_HOST_")]
        if host_keys:
            for key in host_keys:
                suffix = key.replace("DB_HOST_", "")
                name = suffix.lower()

                config = DatabaseConfig(
                    name=name,
                    host=os.environ.get(f"DB_HOST_{suffix}", ""),
                    port=int(os.environ.get(f"DB_PORT_{suffix}", 3306)),
                    user=os.environ.get(f"DB_USER_{suffix}", ""),
                    password=os.environ.get(f"DB_PASSWORD_{suffix}", ""),
                    charset=os.environ.get(f"DB_CHARSET_{suffix}", "utf8mb4"),
                    default_database=os.environ.get(f"DB_NAME_{suffix}")
                )
                if config.host:
                    configs[name] = config

            default_name = os.environ.get("DB_DEFAULT", list(configs.keys())[0] if configs else None)

        if not configs:
            default_config = DatabaseConfig(
                name="default",
                host=os.environ.get("DB_HOST", "192.168.x.x"),
                port=int(os.environ.get("DB_PORT", 3306)),
                user=os.environ.get("DB_USER", ""),
                password=os.environ.get("DB_PASSWORD", ""),
                charset=os.environ.get("DB_CHARSET", "utf8mb4"),
                default_database=os.environ.get("DB_NAME")
            )
            configs["default"] = default_config
            default_name = "default"

        self._configs = configs
        self._default_name = default_name

    def add_config(self, name: str, config: DatabaseConfig):
        """新增数据库配置."""
        self._configs[name] = config

    def get_config(self, name: Optional[str] = None) -> Optional[DatabaseConfig]:
        """获取数据库配置."""
        if name is None:
            name = self._default_name
        return self._configs.get(name)

    def get_all_configs(self) -> Dict[str, DatabaseConfig]:
        """获取所有数据库配置."""
        return self._configs

    def get_database_list(self, config_name: Optional[str] = None) -> List[str]:
        """返回 .env 里声明的库列表，不连库。
        DB_NAME_1=smp,bfpms_prod → ['smp','bfpms_prod']
        """
        config = self.get_config(config_name)
        if not config:
            return []
        return config.databases

    def set_default(self, name: str):
        """设置默认的数据库."""
        if name in self._configs:
            self._default_name = name

    def get_default_name(self) -> Optional[str]:
        """获取默认的数据库配置."""
        return self._default_name
        
    def get_connection_dict(self, config_name: Optional[str] = None,
                            database: Optional[str] = None) -> Dict[str, Any]:
        """获取数据库"""
        config = self.get_config(config_name)
        if not config:
            raise ValueError(f"Database config not found: {config_name or self._default_name}")
        return config.to_dict(database=database)

db_config_manager = DatabaseConfigManager()
