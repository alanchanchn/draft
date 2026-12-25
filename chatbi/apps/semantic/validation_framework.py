# -*- coding: utf-8 -*-
"""通用知识配置校验框架；具体知识类别规则由阶段模块注册。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, List, Optional


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    level: str = "error"
    source: str = "knowledge"
    path: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ValidationResult:
    root: str
    issues: List[ValidationIssue] = field(default_factory=list)
    checked_files: int = 0

    @property
    def valid(self) -> bool:
        return not any(issue.level == "error" for issue in self.issues)

    def to_dict(self) -> dict:
        return {
            "root": self.root,
            "valid": self.valid,
            "checked_files": self.checked_files,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class ValidationContext:
    root: Path
    documents: Any = None


Validator = Callable[[ValidationContext], Iterable[ValidationIssue]]


class ValidatorRegistry:
    """按名称注册校验器，拒绝静默覆盖同名规则。"""
    def __init__(self) -> None:
        self._validators: List[tuple[str, Validator]] = []
        self._names: set[str] = set()

    def register(self, name: str, validator: Validator) -> None:
        if not name or name in self._names:
            raise ValueError(f"校验器名称为空或重复: {name!r}")
        if not callable(validator):
            raise TypeError("validator 必须可调用")
        self._names.add(name)
        self._validators.append((name, validator))

    def run(self, context: ValidationContext) -> ValidationResult:
        result = ValidationResult(root=str(context.root))
        for name, validator in self._validators:
            try:
                result.issues.extend(list(validator(context) or []))
            except Exception as exc:  # noqa: BLE001
                result.issues.append(ValidationIssue(
                    code="VALIDATOR_EXECUTION_FAILED",
                    message=f"校验器 {name} 执行失败: {type(exc).__name__}: {exc}",
                    source=name,
                    path=str(context.root),
                ))
        return result


def run_validators(root: str | Path, validators: Iterable[tuple[str, Validator]]) -> ValidationResult:
    context = ValidationContext(root=Path(root))
    registry = ValidatorRegistry()
    for name, validator in validators:
        registry.register(name, validator)
    return registry.run(context)


__all__ = [
    "ValidationIssue", "ValidationResult", "ValidationContext",
    "ValidatorRegistry", "run_validators",
]
