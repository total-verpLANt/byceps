"""
tests.integration.services.lan_tournament.edit_form_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_edit_conflict,
    tournament_repository,
)


def opened_fingerprint(tournament_id) -> str:
    """Return what an edit page opened right now would post."""
    db.session.expire_all()
    return tournament_edit_conflict.fingerprint(
        tournament_repository.get_tournament(tournament_id, fresh=True)
    )
