# Criterion (AC#2): duplicate name ignoring case and outer spaces —
# Database.create_monitor raises DuplicateNameError for names equal
# ignoring case and outer spaces.

import pytest

from pulseboard.db import Database, DuplicateNameError


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "pulseboard.db"))


def _create(db, name):
    return db.create_monitor(name=name, url="http://example.com", interval_seconds=60)


@pytest.mark.parametrize(
    "second_name",
    ["my site", "MY SITE", "  My Site  ", "  my SITE"],
    ids=["lowercase", "uppercase", "outer-spaces", "leading-spaces-mixed-case"],
)
def test_create_monitor_duplicate_name_ignoring_case_and_outer_spaces_raises(db, second_name):
    _create(db, "My Site")
    with pytest.raises(DuplicateNameError):
        _create(db, second_name)


def test_create_monitor_distinct_name_does_not_raise(db):
    _create(db, "My Site")
    _create(db, "My Other Site")
