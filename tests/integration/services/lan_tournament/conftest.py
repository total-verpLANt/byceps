"""
tests.integration.services.lan_tournament.conftest
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from flask import has_app_context
import flask_babel
import pytest


@pytest.fixture(autouse=True)
def _no_inherited_locale():
    """Drop the locale that an earlier test left in the pushed app context."""
    # `admin_app` holds one app context for the whole session, so a request
    # of the admin app finds the locale of an earlier request there.
    if has_app_context():
        flask_babel.refresh()
