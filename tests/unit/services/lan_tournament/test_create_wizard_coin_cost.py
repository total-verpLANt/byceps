import json
from pathlib import Path
import shutil
import subprocess

import pytest

from byceps.services.lan_tournament import tournament_config_domain_service
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    CREATE_WIZARD_STEP_FIELDS,
)
from byceps.services.lan_tournament.tournament_config_domain_service import (
    normalize_config,
    TournamentConfigInput,
)
from byceps.util.result import Err


_ROOT = Path(__file__).resolve().parents[4]
_RULES = _ROOT / 'byceps/static/behavior/lan_tournament_create_wizard_rules.js'

_NODE_BIN = shutil.which('node')

pytestmark = pytest.mark.skipif(
    _NODE_BIN is None, reason='Node.js is not installed'
)

_COUNTS_STEP = 2


def _node(script: str, *args: str):
    assert _NODE_BIN is not None
    result = subprocess.run(  # noqa: S603 -- fixed local node binary
        [_NODE_BIN, '-e', script, *args],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(result.stdout)


def _js_step_fields() -> list[list[str]]:
    return _node(
        f'console.log(JSON.stringify(require({str(_RULES)!r}).STEP_FIELDS))'
    )


def _js_coin_cost_errors(raw_values: list[str | None]):
    """Return the wizard's `coin_cost` error, or `None`, for each value."""
    script = (
        f'const r = require({str(_RULES)!r});'
        'const raws = JSON.parse(process.argv[1]);'
        'const base = {name: "Cup", category: "MAIN"};'
        'const ctx = {requireStructure: false, limits: {countMax: 1024}};'
        'console.log(JSON.stringify(raws.map((raw) => {'
        '  const values = Object.assign({coin_cost: raw}, base);'
        '  return r.validate(values, ctx).errors.coin_cost || null;'
        '})));'
    )
    return _node(script, json.dumps(raw_values))


def _python_coin_cost_error(value: int | None):
    config_input = TournamentConfigInput(
        name='Cup',
        category='MAIN',
        contestant_type='SOLO',
        game_format='ONE_V_ONE',
        elimination_mode='SINGLE_ELIMINATION',
        coin_cost=value,
    )
    match normalize_config(config_input):
        case Err(errors):
            return errors.get('coin_cost')
        case _:
            return None


def test_coin_cost_in_counts_step():
    python_fields = list(CREATE_WIZARD_STEP_FIELDS[_COUNTS_STEP])
    js_fields = _js_step_fields()[_COUNTS_STEP]

    for fields in (python_fields, js_fields):
        assert 'coin_cost' in fields
        assert fields.index('coin_cost') == fields.index('max_players') + 1

    assert python_fields == js_fields
    assert sum('coin_cost' in step for step in CREATE_WIZARD_STEP_FIELDS) == 1


def test_coin_cost_range_rule_matches_js():
    (rule,) = [
        rule
        for rule in tournament_config_domain_service._COUNT_RULES
        if rule[0] == 'coin_cost'
    ]
    _, minimum, _, maximum = rule
    values = [minimum - 1, minimum, maximum, maximum + 1]

    js_errors = _js_coin_cost_errors([str(value) for value in values])
    python_errors = [_python_coin_cost_error(value) for value in values]

    assert [error is None for error in js_errors] == [
        error is None for error in python_errors
    ]
    assert [error is None for error in js_errors] == [False, True, True, False]

    over_js = js_errors[-1]
    over_python = python_errors[-1]
    assert over_js['msgid'] == over_python.msgid
    assert over_js['params'] == dict(over_python.params)


def test_coin_cost_blank_is_accepted_like_free():
    js_errors = _js_coin_cost_errors(['', '   ', None])

    assert js_errors == [None, None, None]
    assert _python_coin_cost_error(None) is None
