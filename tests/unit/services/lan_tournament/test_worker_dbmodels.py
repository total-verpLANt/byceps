"""
tests.unit.services.lan_tournament.test_worker_dbmodels
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A worker loads only the module of its job, no blueprint. The database
models which that module needs must come with it.
"""

import subprocess
import sys

import pytest


SCRIPT = """
import importlib
import sys

importlib.import_module(sys.argv[1])

from sqlalchemy.exc import NoReferencedTableError
from sqlalchemy.orm import configure_mappers

from byceps.database import db

configure_mappers()

for table in db.metadata.tables.values():
    if not table.name.startswith('lan_tournament'):
        continue
    for key in table.foreign_keys:
        try:
            key.column
        except NoReferencedTableError:
            print(f'{table.name}: {key.target_fullname}')
"""


@pytest.mark.parametrize(
    'module',
    [
        'tournament_invitation_service',
        'tournament_schedule_service',
        'tournament_tmt2_reconcile_service',
    ],
)
def test_job_module_loads_all_referenced_tables(module):
    # A new process: here, other tests have loaded every model.
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            '-c',
            SCRIPT,
            f'byceps.services.lan_tournament.{module}',
        ],
        capture_output=True,
        check=True,
        text=True,
    )

    assert result.stdout == ''
