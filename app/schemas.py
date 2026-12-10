from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import AccountType, EntryStatus


class AccountCreate(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    type: AccountType
    currency: str = Field(default="BRL", pattern=r"^[A-Z]{3}$")

    @field_validator("code", "name")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class AccountPatch(BaseModel):
    is_active: bool


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    code: str
    name: str
    type: AccountType
    currency: str
    is_active: bool
    created_at: datetime


class PeriodCreate(BaseModel):
    label: str = Field(min_length=1, max_length=32)
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def _check_range(self) -> PeriodCreate:
        if self.end_date < self.start_date:
            raise ValueError("end_date must be >= start_date")
        return self


class PeriodOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    label: str
    start_date: date
    end_date: date
    closed_at: datetime | None
    created_at: datetime


class LineIn(BaseModel):
    account_id: str = Field(min_length=1)
    debit_cents: int = Field(default=0, ge=0)
    credit_cents: int = Field(default=0, ge=0)
    memo: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _one_sided(self) -> LineIn:
        if (self.debit_cents > 0) == (self.credit_cents > 0):
            raise ValueError(
                "exactly one of debit_cents/credit_cents must be > 0"
            )
        return self


class EntryCreate(BaseModel):
    memo: str = Field(min_length=1, max_length=500)
    entry_date: date
    lines: list[LineIn] = Field(min_length=2)


class LineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    account_id: str
    debit_cents: int
    credit_cents: int
    memo: str | None
    position: int


class EntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    memo: str
    entry_date: date
    status: EntryStatus
    reversal_of_id: str | None
    posted_at: datetime | None
    created_at: datetime
    lines: list[LineOut]


class ReverseIn(BaseModel):
    entry_date: date
    memo: str | None = Field(default=None, max_length=500)


class BalanceOut(BaseModel):
    account_id: str
    code: str
    type: AccountType
    currency: str
    normal_balance: str
    as_of: date | None
    total_debit_cents: int
    total_credit_cents: int
    balance_cents: int


class CurrencyTrialBalanceOut(BaseModel):
    currency: str
    total_debit_cents: int
    total_credit_cents: int
    balanced: bool


class TrialBalanceOut(BaseModel):
    as_of: date | None
    accounts: list[BalanceOut]
    currencies: list[CurrencyTrialBalanceOut]
    balanced: bool
