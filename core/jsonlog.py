"""One JSON object per log line, so a log can be searched and counted by a program as well as read by a person."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

# "request" and "socket" are what Django adds to its own lines: the request object would write the address with its query text
_PLAIN = set(vars(logging.LogRecord("x", 0, "x", 0, "x", (), None))) | {"message", "asctime", "taskName", "request", "socket"}


class JsonFormatter(logging.Formatter):
    """time, level, logger and message, then whatever was added with extra={...}; a traceback goes in "exc"."""

    def format(self, record: logging.LogRecord) -> str:
        line = {"time": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
                "level": record.levelname, "logger": record.name, "message": record.getMessage()}
        for key, value in record.__dict__.items():
            if key not in _PLAIN and not key.startswith("_"):
                line[key] = value
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str, ensure_ascii=False)
