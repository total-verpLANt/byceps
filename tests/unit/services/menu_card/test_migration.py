from pathlib import Path
import re

from byceps.services.menu_card.dbmodels import (
    DbMenuCard,
    DbMenuCode,
    DbMenuItem,
    DbMenuSection,
)


MIGRATION = (
    Path(__file__).parents[4]
    / 'byceps/services/menu_card/migrations/001_create_menu_cards.sql'
)


def test_constraint_names_match_the_dbmodels():
    sql = MIGRATION.read_text()

    for model in DbMenuCard, DbMenuSection, DbMenuItem, DbMenuCode:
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
