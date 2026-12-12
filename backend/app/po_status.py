"""Keeps canonical_purchase_orders.status in step with approved invoice quantities."""
from collections.abc import Iterable
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models import CanonicalPurchaseOrder, Invoice, InvoiceLineItem
from backend.app.reconciler import po_line_status

BILLED_STATUSES = ("AUTO_APPROVED", "APPROVED")


def _key(value):
    return func.upper(func.trim(value))


async def refresh_po_status(db: AsyncSession, client_id: UUID, po_numbers: Iterable[str | None]) -> int:
    """
    Recomputes the status of every line on the given POs from the quantities
    billed on approved invoices. Call after the invoice and line-item changes
    are flushed. Returns the number of PO lines whose status changed.
    """
    keys = sorted({p.strip().upper() for p in po_numbers if p and p.strip()})
    if not keys:
        return 0

    po_lines = (
        await db.execute(
            select(CanonicalPurchaseOrder).where(
                CanonicalPurchaseOrder.client_id == client_id,
                _key(CanonicalPurchaseOrder.po_number).in_(keys),
            )
        )
    ).scalars().all()
    if not po_lines:
        return 0

    po_key = _key(Invoice.po_number).label("po_key")
    sku_key = _key(InvoiceLineItem.sku).label("sku_key")
    billed_rows = await db.execute(
        select(po_key, sku_key, func.coalesce(func.sum(InvoiceLineItem.qty), 0).label("billed"))
        .join(Invoice, Invoice.id == InvoiceLineItem.invoice_id)
        .where(
            Invoice.client_id == client_id,
            Invoice.status.in_(BILLED_STATUSES),
            _key(Invoice.po_number).in_(keys),
        )
        .group_by(po_key, sku_key)
    )
    billed = {(r.po_key, r.sku_key): Decimal(r.billed) for r in billed_rows}

    changed = 0
    for line in po_lines:
        qty = billed.get((line.po_number.strip().upper(), line.sku.strip().upper()), Decimal("0"))
        status = po_line_status(Decimal(line.ordered_qty), qty)
        if line.status != status:
            line.status = status
            line.updated_at = func.now()
            changed += 1
    return changed
