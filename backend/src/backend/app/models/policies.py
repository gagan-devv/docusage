from pydantic import BaseModel, field_validator
from typing import List, Dict, Any, Optional


class PolicyRule(BaseModel):
    name: str
    query: str
    threshold: float = 0.8

    @field_validator("name", "query")
    @classmethod
    def _non_empty_text(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a non-empty string")
        return value.strip()

    @field_validator("threshold")
    @classmethod
    def _valid_threshold(cls, value: float) -> float:
        if value < 0.0 or value > 1.0:
            raise ValueError("threshold must be between 0.0 and 1.0")
        return float(value)


class PolicyCreate(BaseModel):
    name: str
    rules: List[PolicyRule]

    @field_validator("name")
    @classmethod
    def _non_empty_name(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("name must be a non-empty string")
        return value.strip()


class PolicyResponse(BaseModel):
    id: int
    name: str
    rules: List[Dict[str, Any]]
    org_id: Optional[str] = None
