"""
LLM 配置管理
"""

import os
from dataclasses import dataclass, field
from typing import Optional, Dict, Any


@dataclass
class LLMConfig:
    """LLM 配置"""
    provider: str = "deepseek"
    model_name: str = "deepseek-chat"
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    timeout: int = 120
    temperature: float = 0.3
    max_tokens: int = 2000
    extra_params: Dict[str, Any] = field(default_factory=dict)
    
    @classmethod
    def from_env(cls, env_file: Optional[str] = None) -> "LLMConfig":
        """从环境变量加载配置"""
        # 如果指定了 .env 文件，加载它
        if env_file and os.path.exists(env_file):
            try:
                from dotenv import load_dotenv
                load_dotenv(env_file)
            except ImportError:
                pass
        
        provider = os.getenv("LLM_PROVIDER", "deepseek").lower()
        
        if provider == "deepseek":
            return cls(
                provider=provider,
                model_name=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
                api_key=os.getenv("DEEPSEEK_API_KEY"),
                base_url=os.getenv("DEEPSEEK_BASE_URL"),
                timeout=int(os.getenv("DEEPSEEK_TIMEOUT", 120)),
                temperature=float(os.getenv("DEEPSEEK_TEMPERATURE", 0.3)),
                max_tokens=int(os.getenv("DEEPSEEK_MAX_TOKENS", 2000)),
                extra_params={
                    "top_p": float(os.getenv("DEEPSEEK_TOP_P", 0.9)),
                    "frequency_penalty": float(os.getenv("DEEPSEEK_FREQUENCY_PENALTY", 0.0)),
                    "presence_penalty": float(os.getenv("DEEPSEEK_PRESENCE_PENALTY", 0.0)),
                }
            )
        elif provider == "openai":
            return cls(
                provider=provider,
                model_name=os.getenv("OPENAI_MODEL", "gpt-3.5-turbo"),
                api_key=os.getenv("OPENAI_API_KEY"),
                base_url=os.getenv("OPENAI_BASE_URL"),
                timeout=int(os.getenv("OPENAI_TIMEOUT", 60)),
                temperature=float(os.getenv("OPENAI_TEMPERATURE", 0.3)),
                max_tokens=int(os.getenv("OPENAI_MAX_TOKENS", 2000)),
            )
        else:
            raise ValueError(f"未知的 LLM 提供商: {provider}")
    
    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "provider": self.provider,
            "model_name": self.model_name,
            "base_url": self.base_url,
            "timeout": self.timeout,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
