from pydantic import BaseModel
from typing import Dict, Any, Union, Optional
from datetime import datetime

class ContractCreate(BaseModel):
    name: str
    file_path: str
    metadata: Dict[str, Any]

class ContractResponse(BaseModel):
    id: Union[str, int]
    name: str
    file_path: str
    metadata: Dict[str, Any]
    created_at: datetime
    updated_at: Optional[datetime] = None
    ingestion_status: str = "pending"
    ingestion_error: Optional[str] = None
    task_id: Optional[str] = None

class EvalResponse(BaseModel):
    id: int
    contract_id: Union[str, int]
    metric_name: str
    value: float
    timestamp: datetime