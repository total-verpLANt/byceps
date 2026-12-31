import pytest

from byceps.services.lan_tournament import (
    tournament_live_service,
    tournament_tmt2_repository,
)


@pytest.fixture(autouse=True)
def _stub_live_states(monkeypatch):
    """Page views read a state value, but unit tests have no database."""
    for name in ('get_match_state', 'get_tournament_state', 'get_own_state'):
        monkeypatch.setattr(
            tournament_live_service, name, lambda *args: '0' * 32
        )


@pytest.fixture(autouse=True)
def _stub_tmt2_settings(monkeypatch):
    """The wizard looks up the TMT2 settings of the party."""
    monkeypatch.setattr(
        tournament_tmt2_repository, 'find_settings', lambda party_id: object()
    )


@pytest.fixture(autouse=True)
def _stub_tmt2_sessions(monkeypatch):
    """A match page looks up the open server session of its match."""
    monkeypatch.setattr(
        tournament_tmt2_repository,
        'find_open_session_for_match',
        lambda match_id: None,
    )
