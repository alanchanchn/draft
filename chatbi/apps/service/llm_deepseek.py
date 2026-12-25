"""
DeepSeek LLM 服务实现
"""

import os
import json
from typing import List, Dict, Optional, Generator
import requests
from .llm_service import BaseLLMService, ChatResponse

# 可选导入 sseclient，如果未安装则降级处理
try:
    import sseclient
except ImportError:
    sseclient = None


class DeepSeekService(BaseLLMService):
    """DeepSeek API 服务"""
    
    DEFAULT_BASE_URL = "https://api.deepseek.com"
    DEFAULT_MODEL = "deepseek-chat"
    
    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model_name: Optional[str] = None,
        timeout: int = 120,
        **kwargs
    ):
        super().__init__(model_name=model_name or self.DEFAULT_MODEL, **kwargs)
        
        self.api_key = api_key or os.getenv("DEEPSEEK_API_KEY")
        if not self.api_key:
            raise ValueError(
                "DEEPSEEK_API_KEY 是必须的. "
                "通过环境变量或构造函数设置 DEEPSEEK_API_KEY ."
            )
        
        self.base_url = base_url or os.getenv("DEEPSEEK_BASE_URL") or self.DEFAULT_BASE_URL
        self.timeout = timeout
        
        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
    
    def _build_payload(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = 2000,
        stream: bool = False,
        **kwargs
    ) -> Dict:
        """构建请求 payload"""
        payload = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
            "stream": stream,
        }
        
        if max_tokens:
            payload["max_tokens"] = max_tokens
        
        # 合并额外参数
        payload.update(self.config.get("extra_params", {}))
        payload.update(kwargs)
        
        return payload
    
    def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = 2000,
        **kwargs
    ) -> ChatResponse:
        """同步对话"""
        url = f"{self.base_url}/v1/chat/completions"
        payload = self._build_payload(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
            **kwargs
        )
        
        try:
            response = requests.post(
                url,
                headers=self.headers,
                json=payload,
                timeout=self.timeout
            )
            response.raise_for_status()
            
            data = response.json()
            
            choice = data.get("choices", [{}])[0]
            message = choice.get("message", {})
            
            return ChatResponse(
                content=message.get("content", ""),
                model=data.get("model", self.model_name),
                usage=data.get("usage"),
                finish_reason=choice.get("finish_reason")
            )
            
        except requests.exceptions.RequestException as e:
            raise RuntimeError(f"DeepSeek API 请求失败: {e}")
    
    def stream_chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = 2000,
        **kwargs
    ) -> Generator[str, None, None]:
        """流式对话"""
        # 检查 sseclient 是否可用
        if sseclient is None:
            raise ImportError("请安装 sseclient-py: pip install sseclient-py")
        
        url = f"{self.base_url}/v1/chat/completions"
        payload = self._build_payload(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            **kwargs
        )
        
        try:
            response = requests.post(
                url,
                headers=self.headers,
                json=payload,
                stream=True,
                timeout=self.timeout
            )
            response.raise_for_status()
            
            client = sseclient.SSEClient(response)
            
            for event in client.events():
                if event.data == "[DONE]":
                    break
                
                try:
                    data = json.loads(event.data)
                    delta = data.get("choices", [{}])[0].get("delta", {})
                    content = delta.get("content", "")
                    if content:
                        yield content
                except json.JSONDecodeError:
                    continue
                
        except requests.exceptions.RequestException as e:
            raise RuntimeError(f"DeepSeek API 流式请求失败: {e}")


# 注册到工厂
from .llm_service import LLMServiceFactory
LLMServiceFactory.register("deepseek", DeepSeekService)
