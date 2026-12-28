"""Refunds: a purchase can be refunded within 30 days, the 30th day included."""

from datetime import date

WINDOW_DAYS = 30


def refund_eligible(purchased: date, requested: date) -> bool:
    days = (requested - purchased).days
    return 0 <= days <= WINDOW_DAYS
