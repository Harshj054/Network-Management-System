"""Capture must be impossible to forget.

A process that writes audited rows without the flush listeners registered
commits changes with no trail, and that failure is invisible: no error, no
log line, no gap the UI can show. So the property under test is not "main.py
calls install()" but "importing a model is enough".
"""
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def _probe(code: str) -> str:
    """Run code in a fresh interpreter, so nothing this suite imported counts."""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND, capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "SECRET_KEY": "t",
             "FERNET_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMA=",
             "PYTHONPATH": str(BACKEND)},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_importing_one_model_installs_capture():
    out = _probe(
        "from app.models.device import Device\n"
        "from app.audit import recorder\n"
        "print(recorder._INSTALLED)"
    )
    assert out == "True"


def test_listeners_are_bound_to_the_session_class():
    """Bound to Session, not to one sessionmaker.

    The workers build their own sessions; a listener attached to
    AsyncSessionLocal alone would miss every one of them.
    """
    out = _probe(
        "from app.models.device import Device\n"
        "from sqlalchemy import event\n"
        "from sqlalchemy.orm import Session\n"
        "from app.audit import recorder\n"
        "print(event.contains(Session, 'before_flush', recorder._audit_before_flush),"
        " event.contains(Session, 'after_flush', recorder._audit_after_flush),"
        " event.contains(Session, 'after_rollback', recorder._audit_discard))"
    )
    assert out == "True True True"


def test_metric_is_not_audited():
    """The hot path must stay out of the chain.

    The poller writes thousands of samples per cycle. If Metric were ever
    added to the registry, every one would queue behind the audit advisory
    lock.
    """
    out = _probe(
        "from app.audit.registry import AUDITED\n"
        "from app.models.metric import Metric\n"
        "from app.models.syslog import Syslog\n"
        "print(Metric in AUDITED, Syslog in AUDITED)"
    )
    assert out == "False False"
