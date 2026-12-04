"""Request bodies for the finance API."""

import datetime as dt
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

Money = Decimal
PayMode = Literal["bank", "cash"]


class BusinessIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    gstin: str | None = None
    state_code: str | None = Field(None, description="Required when there is no GSTIN")
    pan: str | None = None
    address: str = ""
    email: str | None = None
    phone: str | None = None
    invoice_prefix: str = Field("INV", pattern=r"^[A-Z0-9]{1,6}$")
    round_off_invoices: bool = True
    bank_details: str = ""


class CustomerIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    gstin: str | None = None
    state_code: str | None = None
    address: str = ""
    email: str | None = None
    phone: str | None = None


class VendorIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    gstin: str | None = None
    pan: str | None = None
    state_code: str | None = None
    is_individual: bool = False
    email: str | None = None


class HsnRateIn(BaseModel):
    rate: Decimal
    description: str = ""


class InvoiceLineIn(BaseModel):
    description: str = Field(min_length=1, max_length=300)
    hsn_code: str
    quantity: Decimal = Field(gt=0)
    unit_price: Money = Field(ge=0)
    unit: str = "NOS"
    discount: Money = Field(Decimal(0), ge=0)


class InvoiceIn(BaseModel):
    customer_id: int
    lines: list[InvoiceLineIn] = Field(min_length=1)
    issue_date: dt.date | None = None
    due_days: int = Field(15, ge=0, le=365)
    place_of_supply: str | None = Field(None, description="State code; defaults to the customer's state")
    notes: str = ""


class SendIn(BaseModel):
    to: str | None = Field(None, description="Defaults to the customer's email")


class PaymentIn(BaseModel):
    amount: Money = Field(ge=0)
    tds_amount: Money = Field(Decimal(0), ge=0, description="TDS the customer withheld")
    mode: PayMode = "bank"
    date: dt.date | None = None
    reference: str = ""


class ExpenseIn(BaseModel):
    category: str
    taxable_amount: Money = Field(gt=0, description="Bill amount before GST")
    gst_rate: Decimal = Decimal(0)
    vendor_id: int | None = None
    description: str = ""
    bill_number: str = ""
    date: dt.date | None = None
    paid_via: Literal["bank", "cash", "unpaid"] = "bank"
    tds_section: str | None = None
    itc_eligible: bool | None = None


class PayExpenseIn(BaseModel):
    via: PayMode = "bank"
    date: dt.date | None = None


class CapitalIn(BaseModel):
    amount: Money = Field(gt=0)
    via: PayMode = "bank"
    date: dt.date | None = None
    memo: str = "Owner's capital"


class TdsPreviewIn(BaseModel):
    vendor_id: int
    section: str
    amount: Money = Field(gt=0)
    date: dt.date | None = None


class TdsDepositIn(BaseModel):
    amount: Money = Field(gt=0)
    via: PayMode = "bank"
    date: dt.date | None = None
    challan: str = ""


class GstCalcIn(BaseModel):
    amount: Money = Field(ge=0, description="Taxable value")
    hsn_code: str
    place_of_supply: str | None = Field(None, description="State code; defaults to the business's own state")


class SettleIn(BaseModel):
    paid_on: dt.date | None = None
    via: PayMode = "bank"


class AffordabilityIn(BaseModel):
    amount: Money = Field(gt=0)
    purpose: str = ""


class DecisionIn(BaseModel):
    token: str


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    thread_id: str | None = None
