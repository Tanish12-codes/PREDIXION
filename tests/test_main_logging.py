"""Pacer logs must reach stdout (the only stream ECS awslogs ships), PII-masked.

Before this, setup_logging wrote to a file only with propagate=False: in
production CloudWatch received nothing, so every log-metric alarm was blind.
"""
import io
import logging
import sys

from pacer.logging_utils import setup_logging
from pacer.main import log_to_stdout


def test_pacer_logs_reach_stdout_with_phone_masked(tmp_path, monkeypatch):
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    logger = setup_logging(str(tmp_path / "pacer.log"))
    handler = log_to_stdout(logger)
    try:
        # A raw number reaching a log call (e.g. inside a vendor exception message).
        logging.getLogger("pacer.dispatcher").warning(
            "dial failed borrower=7 err=carrier rejected 9526018159")
        logging.getLogger("pacer.dispatcher").info("dialing borrower=7 phone=XXXXXX8159 attempt=1")
    finally:
        logger.removeHandler(handler)
    text = out.getvalue()
    assert "dialing borrower=7" in text          # the Dials metric filter's pattern
    assert "9526018159" not in text              # the PII metric filter must stay at 0
    assert "XXXXXX8159" in text


def test_tracebacks_on_stdout_do_not_leak_phone_numbers(tmp_path, monkeypatch):
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    logger = setup_logging(str(tmp_path / "pacer.log"))
    handler = log_to_stdout(logger)
    try:
        try:
            raise RuntimeError("vendor rejected 9526018159")
        except RuntimeError:
            logging.getLogger("pacer.dispatcher").exception("worker 3: unhandled error for borrower 7")
    finally:
        logger.removeHandler(handler)
    text = out.getvalue()
    assert "Traceback" in text and "unhandled error" in text
    assert "9526018159" not in text
