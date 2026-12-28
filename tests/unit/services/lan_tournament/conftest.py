import pytest

from byceps.services.lan_tournament import tournament_live_service


@pytest.fixture(autouse=True)
def _stub_live_states(monkeypatch):
    """Page views read a state value, but unit tests have no database."""
    for name in ('get_match_state', 'get_tournament_state', 'get_own_state'):
        monkeypatch.setattr(
            tournament_live_service, name, lambda *args: '0' * 32
        )
