import datetime as dt
import uuid
from decimal import Decimal
from enum import Enum

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from archon.core.db import Base, Money, ScaledDecimal
from archon.finance.money import ZERO

Rate = ScaledDecimal(2)
Quantity = ScaledDecimal(3)


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# Enum columns store and hold the plain .value string; members compare equal to it, but hash
# differently, so always assign `.value`.
class InvoiceStatus(str, Enum):
    DRAFT = "draft"
    ISSUED = "issued"
    PARTIALLY_PAID = "partially_paid"
    PAID = "paid"
    CANCELLED = "cancelled"


class PaymentMode(str, Enum):
    BANK = "bank"
    CASH = "cash"


class ExpensePaidVia(str, Enum):
    BANK = "bank"
    CASH = "cash"
    UNPAID = "unpaid"


class AccountType(str, Enum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    INCOME = "income"
    EXPENSE = "expense"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    EXECUTED = "executed"
    REJECTED = "rejected"
    FAILED = "failed"


class Business(Base):
    """The tenant. Every other record belongs to exactly one business."""

    __tablename__ = "businesses"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    gstin: Mapped[str | None] = mapped_column(String(15))
    pan: Mapped[str | None] = mapped_column(String(10))
    state_code: Mapped[str] = mapped_column(String(2))
    address: Mapped[str] = mapped_column(Text, default="")
    email: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(20))
    invoice_prefix: Mapped[str] = mapped_column(String(6), default="INV")
    round_off_invoices: Mapped[bool] = mapped_column(Boolean, default=True)
    bank_details: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    gstin: Mapped[str | None] = mapped_column(String(15))
    state_code: Mapped[str | None] = mapped_column(String(2))
    address: Mapped[str] = mapped_column(Text, default="")
    email: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(20))


class Vendor(Base):
    __tablename__ = "vendors"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    gstin: Mapped[str | None] = mapped_column(String(15))
    pan: Mapped[str | None] = mapped_column(String(10))
    state_code: Mapped[str | None] = mapped_column(String(2))
    is_individual: Mapped[bool] = mapped_column(Boolean, default=False)
    email: Mapped[str | None] = mapped_column(String(200))


class HsnRate(Base):
    """Owner-confirmed GST rate per HSN/SAC code: the only source of rates for sales invoices."""

    __tablename__ = "hsn_rates"
    __table_args__ = (UniqueConstraint("business_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    code: Mapped[str] = mapped_column(String(8))
    rate: Mapped[Decimal] = mapped_column(Rate)
    description: Mapped[str] = mapped_column(String(200), default="")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (UniqueConstraint("business_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    number: Mapped[str | None] = mapped_column(String(16))  # assigned on issue; GST caps it at 16 chars
    status: Mapped[InvoiceStatus] = mapped_column(String(20), default=InvoiceStatus.DRAFT.value)
    issue_date: Mapped[dt.date] = mapped_column(Date)
    due_date: Mapped[dt.date] = mapped_column(Date)
    place_of_supply: Mapped[str] = mapped_column(String(2))
    is_inter_state: Mapped[bool] = mapped_column(Boolean)
    taxable_total: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    cgst_total: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    sgst_total: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    igst_total: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    round_off: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    grand_total: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    amount_paid: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    tds_deducted: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

    customer: Mapped[Customer] = relationship()
    lines: Mapped[list["InvoiceLine"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", order_by="InvoiceLine.id"
    )

    @property
    def total_tax(self) -> Decimal:
        return self.cgst_total + self.sgst_total + self.igst_total

    @property
    def balance_due(self) -> Decimal:
        return self.grand_total - self.amount_paid - self.tds_deducted


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    description: Mapped[str] = mapped_column(String(300))
    hsn_code: Mapped[str] = mapped_column(String(8))
    quantity: Mapped[Decimal] = mapped_column(Quantity)
    unit: Mapped[str] = mapped_column(String(10), default="NOS")
    unit_price: Mapped[Decimal] = mapped_column(Money)
    discount: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    taxable_value: Mapped[Decimal] = mapped_column(Money)
    gst_rate: Mapped[Decimal] = mapped_column(Rate)
    cgst: Mapped[Decimal] = mapped_column(Money)
    sgst: Mapped[Decimal] = mapped_column(Money)
    igst: Mapped[Decimal] = mapped_column(Money)

    invoice: Mapped[Invoice] = relationship(back_populates="lines")

    @property
    def total(self) -> Decimal:
        return self.taxable_value + self.cgst + self.sgst + self.igst


class Payment(Base):
    """Money received against an invoice. TDS withheld by the customer is credited separately."""

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    date: Mapped[dt.date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Money)
    tds_amount: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    mode: Mapped[PaymentMode] = mapped_column(String(10))
    reference: Mapped[str] = mapped_column(String(100), default="")


class Expense(Base):
    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id"))
    date: Mapped[dt.date] = mapped_column(Date)
    category: Mapped[str] = mapped_column(String(40))
    description: Mapped[str] = mapped_column(String(300), default="")
    bill_number: Mapped[str] = mapped_column(String(50), default="")
    taxable_amount: Mapped[Decimal] = mapped_column(Money)
    gst_rate: Mapped[Decimal] = mapped_column(Rate, default=ZERO)
    cgst: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    sgst: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    igst: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    itc_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    tds_section: Mapped[str | None] = mapped_column(String(10))
    tds_base: Mapped[Decimal] = mapped_column(Money, default=ZERO)  # amount the deduction covered (incl. backlog)
    tds_amount: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    paid_via: Mapped[ExpensePaidVia] = mapped_column(String(10))
    paid_on: Mapped[dt.date | None] = mapped_column(Date)

    vendor: Mapped[Vendor | None] = relationship()

    @property
    def total(self) -> Decimal:
        return self.taxable_amount + self.cgst + self.sgst + self.igst

    @property
    def net_payable(self) -> Decimal:
        return self.total - self.tds_amount


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (UniqueConstraint("business_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    code: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(100))
    type: Mapped[AccountType] = mapped_column(String(10))


class JournalEntry(Base):
    __tablename__ = "journal_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    memo: Mapped[str] = mapped_column(String(300))
    source_type: Mapped[str] = mapped_column(String(30))
    source_id: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    lines: Mapped[list["JournalLine"]] = relationship(back_populates="entry", cascade="all, delete-orphan")


class JournalLine(Base):
    __tablename__ = "journal_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("journal_entries.id"), index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    debit: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    credit: Mapped[Decimal] = mapped_column(Money, default=ZERO)

    entry: Mapped[JournalEntry] = relationship(back_populates="lines")
    account: Mapped[Account] = relationship()


class GstSettlement(Base):
    """One GSTR-3B period settled: ITC set off and cash paid. Prevents settling a month twice."""

    __tablename__ = "gst_settlements"
    __table_args__ = (UniqueConstraint("business_id", "period"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    period: Mapped[str] = mapped_column(String(7))  # YYYY-MM
    paid_on: Mapped[dt.date] = mapped_column(Date)
    details: Mapped[dict] = mapped_column(JSON)
    journal_entry_id: Mapped[int] = mapped_column(ForeignKey("journal_entries.id"))


class PendingAction(Base):
    """An external or tax-master action waiting for a human. Only the approval API executes it."""

    __tablename__ = "pending_actions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    action_type: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSON)
    summary: Mapped[str] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[ApprovalStatus] = mapped_column(String(10), default=ApprovalStatus.PENDING.value)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSON)
