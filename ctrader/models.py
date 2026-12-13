"""Minimal dataclasses for the ctrader connection layer."""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class OrderResult(BaseModel):
    """Result of an order sent to the broker."""
    success: bool
    ticket: Optional[int] = None
    price: Optional[float] = None
    volume: Optional[float] = None
    error: Optional[str] = None
    timestamp: datetime = Field(default_factory=datetime.now)


class AccountInfo(BaseModel):
    """Current account information from the broker."""
    balance: float
    equity: float
    margin: float
    free_margin: float
    leverage: int
    currency: str = "USD"
    name: str
