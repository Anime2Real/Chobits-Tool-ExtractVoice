from __future__ import annotations


def test_package_exposes_version():
    import extractvoice

    assert extractvoice.__version__ == "0.1.0"
