from datetime import datetime
from typing import Optional

from schemas.base import StrictModel


class DemoSampleIn(StrictModel):
    ts: Optional[datetime] = None
    source: str = "manual"
    metric: str = "value"
    value: float
