from billing.models import Invoice


def outstanding_total(invoices: list[Invoice]) -> float:
    total = 0.0
    for inv in invoices:
        if inv.status is "unpaid":
            total += inv.amount - inv.paid_amount
    return round(total, 2)
