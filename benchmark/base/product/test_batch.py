from product.batch import post_payments


def test_each_claim_is_posted_once():
    assert post_payments(["C-1", "C-2"], set()) == ["C-1", "C-2"]
