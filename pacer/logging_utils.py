import logging
import os
import re

# Indian mobile numbers (same shape sim/report.py audits for).
_PHONE_RE = re.compile(r"(?<!\d)([6-9]\d{5})(\d{4})(?!\d)")


def mask_phone(phone: str) -> str:
    """'9526018159' -> 'XXXXXX8159'. Enough for ops to correlate, useless to a leak."""
    return "X" * max(len(phone) - 4, 0) + phone[-4:]


class RedactPIIFilter(logging.Filter):
    """Defence in depth: masks any mobile number that reaches a log line,
    including ones inside exception messages from third-party code."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        red = _PHONE_RE.sub(lambda m: "X" * 6 + m.group(2), msg)
        if red != msg:
            record.msg, record.args = red, None
        return True


class RedactingFormatter(logging.Formatter):
    """Redacts the fully formatted line, including tracebacks and exception
    messages, which a record-level filter never sees."""

    def format(self, record: logging.LogRecord) -> str:
        return _PHONE_RE.sub(lambda m: "X" * 6 + m.group(2), super().format(record))


def setup_logging(path: str = "logs/pacer.log", append: bool = True) -> logging.Logger:
    """File logging with PII redaction.

    append=True (the service default): a restart must not wipe the evidence of
    what happened before it. On 24-Nov two restarts (13:10, 17:30) would each
    have erased the morning's log. The simulator passes append=False so each
    simulated day is measured on its own (sim/report.py counts lines in the file).
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    logger = logging.getLogger("pacer")
    logger.handlers.clear()
    logger.filters.clear()
    logger.setLevel(logging.INFO)
    fh = logging.FileHandler(path, mode="a" if append else "w")
    fh.setFormatter(RedactingFormatter("%(levelname)s %(name)s %(message)s"))
    fh.addFilter(RedactPIIFilter())
    logger.addHandler(fh)
    logger.propagate = False
    return logger
