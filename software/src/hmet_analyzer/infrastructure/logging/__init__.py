"""Shared logging services for the HMET desktop application."""

from .logger import (
    LoggingPaths,
    current_log_context,
    default_log_dir,
    flush_logging,
    install_qt_message_handler,
    log_context,
    log_event,
    log_signal,
    logged_operation,
    logger,
    new_operation_id,
    set_log_context,
    setup_logging,
    shutdown_logging,
)
from .session_console import (
    ConsoleLine,
    clear_console,
    console_line_count,
    console_lines_since,
    export_console,
)
from .qt import (
    QtActionAudit,
    QtSignalAudit,
    install_signal_audit,
    install_ui_action_audit,
)

__all__ = [
    "ConsoleLine",
    "clear_console",
    "console_line_count",
    "console_lines_since",
    "export_console",
    "LoggingPaths",
    "current_log_context",
    "default_log_dir",
    "flush_logging",
    "install_qt_message_handler",
    "log_context",
    "log_event",
    "log_signal",
    "logged_operation",
    "logger",
    "new_operation_id",
    "set_log_context",
    "setup_logging",
    "shutdown_logging",
    "QtActionAudit",
    "QtSignalAudit",
    "install_signal_audit",
    "install_ui_action_audit",
]
