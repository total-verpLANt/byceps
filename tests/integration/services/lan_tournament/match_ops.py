"""
tests.integration.services.lan_tournament.match_ops
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The match set-up glue of the unit suite, for the database tests.
"""

from tests.unit.services.lan_tournament.match_ops import (
    build_ffa_round,
    play_ffa_advance,
    write_score,
)


__all__ = ['build_ffa_round', 'play_ffa_advance', 'write_score']
