"""The record every server's listed items are held in."""
from dataclasses import replace

import pytest

from util.media_server.types import MediaServerItem


def _item() -> MediaServerItem:
    return MediaServerItem(item_id="1", item_type="movie", title="Film", year=2020, provider_ids={"tmdb": "9"})


def test_an_item_record_carries_no_field_table_of_its_own():
    assert not hasattr(_item(), "__dict__")


def test_an_item_record_takes_no_field_it_does_not_declare():
    with pytest.raises(AttributeError):
        _item().undeclared = 1


def test_a_copy_of_an_item_record_carries_the_same_values_with_the_changed_one():
    item = _item()
    copy = replace(item, title="Other")
    assert (copy.title, copy.year, copy.provider_ids) == ("Other", 2020, {"tmdb": "9"})
    assert item.title == "Film"
