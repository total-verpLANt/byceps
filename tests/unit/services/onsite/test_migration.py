from pathlib import Path
import re

from byceps.services.onsite.dbmodels import (
    DbNote,
    DbOnsiteSettings,
    DbScheduleEntry,
    DbServer,
)


MIGRATION = (
    Path(__file__).parents[4]
    / 'byceps/services/onsite/migrations/001_create_onsite.sql'
)


def test_constraint_names_match_the_dbmodels():
    sql = MIGRATION.read_text()

    for model in DbOnsiteSettings, DbScheduleEntry, DbServer, DbNote:
        table = model.__table__

        body = re.search(
            rf'CREATE TABLE IF NOT EXISTS {table.name} \((.*?)\n\);',
            sql,
            re.DOTALL,
        ).group(1)
        constraint_names = set(re.findall(r'CONSTRAINT (\w+)', body))
        index_names = set(
            re.findall(rf'INDEX IF NOT EXISTS (\w+)\s+ON {table.name}\b', sql)
        )

        assert constraint_names == {
            c.name for c in table.constraints if isinstance(c.name, str)
        }
        assert index_names == {index.name for index in table.indexes}
