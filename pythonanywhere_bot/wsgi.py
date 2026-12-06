"""WSGI entrypoint. PythonAnywhere imports ``application`` from this module."""

from pythonanywhere_bot.app import app as application
from pythonanywhere_bot.logging_setup import configure_logging

configure_logging()
