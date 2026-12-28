import pytest

from product.claims import Forbidden, get_claim


def test_member_reads_own_claim():
    assert get_claim("C-1", "M-1").amount == 120.0


def test_other_member_is_refused():
    with pytest.raises(Forbidden):
        get_claim("C-2", "M-1")
