"""
tests.unit.blueprints.test_module_guards
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import subprocess
import sys

import pytest


_ROOT = Path(__file__).resolve().parents[3]

# Hide one package, then register the blueprints of both apps. It runs in
# its own process, as the imports must be fresh.
_SCRIPT = """
import sys

from flask import Flask
from structlog.testing import capture_logs

hidden = 'byceps.services.' + sys.argv[1]
sys.modules[hidden] = None

from byceps.blueprints.admin import register_admin_blueprints
from byceps.blueprints.site import register_site_blueprints

for register in register_admin_blueprints, register_site_blueprints:
    app = Flask('byceps')
    with capture_logs() as logs:
        register(app)
    for entry in logs:
        if entry['log_level'] == 'warning':
            print(register.__name__, entry['event'], entry.get('module', ''))
    for name in app.blueprints:
        print(register.__name__, 'blueprint', name)
"""

_ADMIN = 'register_admin_blueprints'
_SITE = 'register_site_blueprints'


@pytest.mark.parametrize(
    ('package', 'skipped', 'apps'),
    [
        ('lan_tournament', ['lan_tournament'], [_ADMIN, _SITE]),
        ('pizza_delivery', ['pizza_delivery'], [_ADMIN, _SITE]),
        ('menu_card', ['menu_card'], [_ADMIN, _SITE]),
        ('ticket_sale', ['ticket_sale'], [_SITE]),
        ('onsite', ['onsite'], [_ADMIN, _SITE]),
        ('projector', ['projector'], [_ADMIN, _SITE]),
        (
            'announcement',
            ['announcement', 'onsite', 'projector'],
            [_ADMIN, _SITE],
        ),
    ],
)
def test_app_starts_without_package(package, skipped, apps):
    result = subprocess.run(  # noqa: S603 -- this interpreter
        [sys.executable, '-c', _SCRIPT, package],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=100,
        check=False,
    )

    assert result.returncode == 0, result.stderr[-3000:]
    lines = result.stdout.splitlines()
    for app in apps:
        for name in skipped:
            assert any(
                line.startswith(app) and 'skipping' in line and name in line
                for line in lines
            ), (app, name, result.stdout)
