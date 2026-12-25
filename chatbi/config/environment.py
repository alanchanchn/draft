# -*- coding: utf-8 -*-
"""
ChatBI 环境变量加载模块。

统一加载项目环境配置文件。
环境文件路径由 config.paths 统一提供。
"""

from dotenv import load_dotenv

from config.paths import ENV_FILE


def load_environment():
    """
    加载项目环境变量。

    默认读取 apps/service/.env。
    不覆盖当前系统中已经存在的环境变量。
    本函数使用默认覆盖语义（override=False），不覆盖进程已有环境变量。
    apps/service/db_config.py 出于历史原因仍使用 load_dotenv(str(ENV_FILE), override=True)，两者语义不同，不要互相替换。
    """
    load_dotenv(str(ENV_FILE))