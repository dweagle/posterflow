"""Freed memory handed back to the system: the C library's own call where it has one, nothing elsewhere."""
import pytest

import core.process_memory as pm


def test_hand_back_memory_asks_the_c_library_for_everything_it_has_free(monkeypatch):
    asked = []
    monkeypatch.setattr(pm, "_trim", asked.append)

    pm.hand_back_memory()

    assert asked == [0]


def test_hand_back_memory_does_nothing_where_the_c_library_has_no_such_call(monkeypatch):
    monkeypatch.setattr(pm, "_trim", None)

    pm.hand_back_memory()


def test_only_glibc_on_linux_is_asked(monkeypatch):
    def missing(name):
        raise OSError("no such library")

    monkeypatch.setattr(pm.sys, "platform", "darwin")
    assert pm._c_library_trim() is None

    monkeypatch.setattr(pm.sys, "platform", "linux")
    monkeypatch.setattr(pm.ctypes, "CDLL", missing)
    assert pm._c_library_trim() is None

    # another C library: it loads, the call is not in it
    monkeypatch.setattr(pm.ctypes, "CDLL", lambda name: object())
    assert pm._c_library_trim() is None


@pytest.mark.skipif(pm._trim is None, reason="this C library has no malloc_trim")
def test_the_real_call_runs():
    pm.hand_back_memory()
