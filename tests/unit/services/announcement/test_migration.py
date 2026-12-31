from pathlib import Path
import re

from byceps.services.announcement.dbmodels import (
    DbAnnouncement,
    DbAnnouncementLogEntry,
    DbAnnouncementRead,
    DbAnnouncementTemplate,
    DbAnnouncementUpdate,
)


MIGRATION = (
    Path(__file__).parents[4]
    / 'byceps/services/announcement/migrations/001_create_announcements.sql'
)


def test_constraint_names_match_the_dbmodels():
    sql = MIGRATION.read_text()

    for model in (
        DbAnnouncement,
        DbAnnouncementUpdate,
        DbAnnouncementRead,
        DbAnnouncementTemplate,
        DbAnnouncementLogEntry,
    ):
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


def test_purge_permission_is_granted_to_brand_admin_only():
    sql = MIGRATION.read_text()

    grants = set()
    for statement in re.findall(
        r'INSERT INTO authz_role_permissions.*?;', sql, re.DOTALL
    ):
        roles = re.findall(r"r\.id = '(\w+)'", statement)
        permissions = re.findall(r"'(announcement\.\w+)'", statement)

        assert len(roles) == 1
        grants.update((permission, roles[0]) for permission in permissions)

    assert grants == {
        ('announcement.publish', 'orga'),
        ('announcement.view_log', 'orga'),
        ('announcement.purge_texts', 'brand_admin'),
    }
