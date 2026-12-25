"""
LLM 服务抽象基类
定义统一的接口，方便适配不同的 LLM
"""

from abc import ABC, abstractmethod
from typing import Optional, List, Dict, Generator
from dataclasses import dataclass


@dataclass
class Message:
    """消息结构"""
    role: str  # system, user, assistant
    content: str


@dataclass
class ChatResponse:
    """聊天响应结构"""
    content: str
    model: str
    usage: Optional[Dict[str, int]] = None
    finish_reason: Optional[str] = None


class BaseLLMService(ABC):
    """LLM 服务抽象基类"""
    
    def __init__(self, model_name: str = None, **kwargs):
        self.model_name = model_name
        self.config = kwargs
        
    @abstractmethod
    def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs
    ) -> ChatResponse:
        """同步对话"""
        pass
    
    @abstractmethod
    def stream_chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs
    ) -> Generator[str, None, None]:
        """流式对话"""
        pass
    
    def format_messages(
        self,
        system_prompt: Optional[str] = None,
        user_prompt: Optional[str] = None,
        history: Optional[List[Dict[str, str]]] = None
    ) -> List[Dict[str, str]]:
        """格式化消息"""
        messages = []
        
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        
        if history:
            messages.extend(history)
        
        if user_prompt:
            messages.append({"role": "user", "content": user_prompt})
        
        return messages


class LLMServiceFactory:
    """LLM 服务工厂"""
    
    _services = {}
    
    @classmethod
    def register(cls, name: str, service_class):
        cls._services[name] = service_class
    
    @classmethod
    def get_service(
        cls,
        name: str,
        model_name: str = None,
        **kwargs
    ) -> BaseLLMService:
        service_class = cls._services.get(name)
        if not service_class:
            raise ValueError(
                f"未知的 LLM 服务: {name}. "
                f"可用的: {list(cls._services.keys())}"
            )
        return service_class(model_name=model_name, **kwargs)
    
    @classmethod
    def list_services(cls) -> List[str]:
        return list(cls._services.keys())
