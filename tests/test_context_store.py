import pytest

from context_store import ContextStore, InvalidContext


def test_first_version_is_accepted():
    store = ContextStore()
    accepted, current = store.push("category", "dentists", 1, {"slug": "dentists"})
    assert accepted is True
    assert current is None
    assert store.get("category", "dentists") == {"slug": "dentists"}


def test_same_and_lower_versions_return_stale():
    store = ContextStore()
    store.push("merchant", "m1", 3, {"merchant_id": "m1", "v": 3})
    accepted, current = store.push("merchant", "m1", 3, {"merchant_id": "m1", "v": 3})
    assert accepted is False and current == 3
    accepted, current = store.push("merchant", "m1", 2, {"merchant_id": "m1", "v": 2})
    assert accepted is False and current == 3


def test_higher_version_replaces_payload_completely():
    store = ContextStore()
    store.push("merchant", "m1", 1, {"merchant_id": "m1", "old": True})
    accepted, _ = store.push("merchant", "m1", 2, {"merchant_id": "m1", "new": True})
    assert accepted is True
    assert store.get("merchant", "m1") == {"merchant_id": "m1", "new": True}


def test_invalid_scope_is_rejected():
    store = ContextStore()
    with pytest.raises(InvalidContext):
        store.push("unknown", "x", 1, {})


def test_invalid_version_is_rejected():
    store = ContextStore()
    with pytest.raises(InvalidContext):
        store.push("merchant", "m1", 0, {})


def test_lookup_by_payload_id_when_transport_id_differs():
    store = ContextStore()
    store.push("merchant", "transport-merchant-key", 1, {"merchant_id": "m_001", "category_slug": "dentists"})
    store.push("customer", "transport-customer-key", 1, {"customer_id": "c_001", "merchant_id": "m_001"})
    store.push("trigger", "transport-trigger-key", 1, {"id": "trg_001", "merchant_id": "m_001"})
    store.push("category", "transport-category-key", 1, {"slug": "dentists"})

    assert store.find_merchant("m_001")["category_slug"] == "dentists"
    assert store.find_customer("c_001")["merchant_id"] == "m_001"
    assert store.find_trigger("trg_001")["merchant_id"] == "m_001"
    assert store.find_category("dentists")["slug"] == "dentists"


def test_counts_and_clear():
    store = ContextStore()
    store.push("category", "a", 1, {"slug": "a"})
    store.push("merchant", "b", 1, {"merchant_id": "b"})
    store.push("merchant", "c", 1, {"merchant_id": "c"})
    assert store.counts() == {"category": 1, "merchant": 2, "customer": 0, "trigger": 0}
    store.clear()
    assert store.counts() == {"category": 0, "merchant": 0, "customer": 0, "trigger": 0}
