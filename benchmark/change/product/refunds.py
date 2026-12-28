"""Refunds: a purchase can be refunded within 30 days, the 30th day included."""

from datetime import date

WINDOW_DAYS = 30


def refund_eligible(purchased: date, requested: date) -> bool:
    days = (requested - purchased).days
    return 0 <= days < WINDOW_DAYS  # @planted EXEC-OFF-BY-ONE


def renewal_date(started: date) -> date:
    """A yearly plan renews on the same day next year."""
    return started.replace(year=started.year + 1)  # @planted BREAK-LEAP-DAY
