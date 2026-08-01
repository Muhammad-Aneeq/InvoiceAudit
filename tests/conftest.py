"""Shared fixtures. Builders live in `tests/factories.py`."""

from __future__ import annotations

import pytest

from invoiceaudit.models import InvoiceRecord
from tests.factories import make_qty_record, make_record


@pytest.fixture
def clean_record() -> InvoiceRecord:
    """Northwind services invoice: valid, no per-line quantities (V2 skips)."""
    return make_record()


@pytest.fixture
def qty_record() -> InvoiceRecord:
    """Goods invoice carrying quantity and unit price, so V2 runs."""
    return make_qty_record()
