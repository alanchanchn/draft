# -*- coding: utf-8 -*-
"""ChatBI 项目路径定义。

本模块只负责路径计算，不在导入时创建目录或加载环境变量。
"""

from pathlib import Path


# config/paths.py 的上两级目录为项目根目录
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 项目代码目录
APPS_DIR = PROJECT_ROOT / "apps"
API_DIR = APPS_DIR / "api"
API_ROUTES_DIR = API_DIR / "routes"
# apps/api/routes/chart.py 当前通过 parents[2] / "templates" 定位到此目录
APP_TEMPLATE_DIR = APPS_DIR / "templates"
AGENT_DIR = APPS_DIR / "agent"
RAG_DIR = APPS_DIR / "rag"
SERVICE_DIR = APPS_DIR / "service"
VALIDATOR_DIR = APPS_DIR / "validator"
WORKFLOW_DIR = APPS_DIR / "workflow"

# 脚本、知识库和 Schema 文件
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
KNOWLEDGE_DIR = PROJECT_ROOT / "knowledge"
SCHEMA_DIR = KNOWLEDGE_DIR / "schema"
SCHEMA_FILE = SCHEMA_DIR / "schema.json"

# 前端静态资源和测试目录
STATIC_DIR = PROJECT_ROOT / "static"
TESTS_DIR = PROJECT_ROOT / "tests"

# 当前源码中的环境文件位置
ENV_FILE = SERVICE_DIR / ".env"

# RAG 数据文件默认位置。
# 目录和文件是否存在由部署环境决定。
VECTOR_DIR = PROJECT_ROOT / "vector"
VECTOR_INDEX_FILE = VECTOR_DIR / "chatbi.index"
VECTOR_METADATA_FILE = VECTOR_DIR / "metadata.pkl"


__all__ = [
    "PROJECT_ROOT",
    "APPS_DIR",
    "API_DIR",
    "API_ROUTES_DIR",
    "APP_TEMPLATE_DIR",
    "AGENT_DIR",
    "RAG_DIR",
    "SERVICE_DIR",
    "VALIDATOR_DIR",
    "WORKFLOW_DIR",
    "SCRIPTS_DIR",
    "KNOWLEDGE_DIR",
    "SCHEMA_DIR",
    "SCHEMA_FILE",
    "STATIC_DIR",
    "TESTS_DIR",
    "ENV_FILE",
    "VECTOR_DIR",
    "VECTOR_INDEX_FILE",
    "VECTOR_METADATA_FILE",
]