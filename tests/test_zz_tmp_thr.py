import threading, time, sys
import pytest
from nusagrid.core.document import Document
from test_diagnose import realistic_2000

@pytest.mark.slow
def test_thr(qapp_session):
    from nusagrid.ui.state import UiState
    print("\nTHREADS", [(t.name, t.daemon) for t in threading.enumerate()])
    doc = Document(realistic_2000(), sample=False)
    UiState(doc)
    load = doc.net.loads[0]
    ts = []
    for k in range(6):
        frames_before = {t.name for t in threading.enumerate()}
        t = time.perf_counter()
        doc.edit_field("load", load.id, "mw", "MW", f"{load.mw + 1 + k}", False)
        ts.append(round((time.perf_counter()-t)*1000,1))
    print("WAKTU", ts, "THREADS", [t.name for t in threading.enumerate()])
