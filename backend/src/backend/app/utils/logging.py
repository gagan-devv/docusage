import logging
from pythonjsonlogger import json as jsonlogger


def setup_logging(logger_name: str = "docusage") -> logging.Logger:
    """Configure and return the application logger without mutating the root logger."""
    app_logger = logging.getLogger(logger_name)
    app_logger.setLevel(logging.INFO)

    if not app_logger.handlers:
        formatter = jsonlogger.JsonFormatter(
            fmt="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        app_logger.addHandler(console_handler)

    return app_logger


logger = setup_logging()