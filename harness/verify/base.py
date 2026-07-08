# -*- coding: utf-8 -*-
"""Harness Verify 基类：错误信息含 C 编号与修复建议"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ConstraintValidator:
    """约束验证器基类"""

    constraint_id: str
    _errors: list[str] = field(default_factory=list)

    def add_error(self, message: str) -> None:
        """记录带约束编号的错误"""
        self._errors.append(f"[{self.constraint_id}] {message}")

    def get_errors(self) -> list[str]:
        return list(self._errors)

    def validate(self) -> bool:
        """子类实现具体校验逻辑"""
        raise NotImplementedError

    def clear(self) -> None:
        self._errors.clear()
