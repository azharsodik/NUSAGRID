"""`engine._threads.single_thread_env`: lingkungan induk dipulihkan persis, juga bila dua utas memakainya."""
import os
import threading

import pytest

from nusagrid.engine._threads import THREAD_ENV, single_thread_env


@pytest.mark.parametrize("before", [None, "7"])
def test_dua_utas_memulihkan_persis(monkeypatch, before):
    for k in THREAD_ENV:
        if before is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, before)
    seen: list = []
    inside, release, done_b = threading.Event(), threading.Event(), threading.Event()

    def first():
        with single_thread_env():
            inside.set()
            release.wait(10.0)
            seen.append([os.environ.get(k) for k in THREAD_ENV])

    def second():
        with single_thread_env():
            seen.append([os.environ.get(k) for k in THREAD_ENV])
        done_b.set()

    a, b = threading.Thread(target=first), threading.Thread(target=second)
    a.start()
    assert inside.wait(10.0)
    b.start()
    assert not done_b.wait(0.2)  # utas kedua menunggu: tidak menyimpan "1" milik utas pertama
    release.set()
    a.join(10.0)
    b.join(10.0)
    assert seen == [["1"] * 3] * 2
    assert [os.environ.get(k) for k in THREAD_ENV] == [before] * 3


def test_dipulihkan_sesudah_galat(monkeypatch):
    for k in THREAD_ENV:
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError):
        with single_thread_env():
            raise RuntimeError("uji")
    assert not any(k in os.environ for k in THREAD_ENV)
