from datetime import date, timedelta

from product.refunds import refund_eligible

BOUGHT = date(2026, 3, 2)


def test_same_day_is_eligible():
    assert refund_eligible(BOUGHT, BOUGHT)


def test_day_30_is_eligible():
    assert refund_eligible(BOUGHT, BOUGHT + timedelta(days=30))


def test_day_31_is_refused():
    assert not refund_eligible(BOUGHT, BOUGHT + timedelta(days=31))
