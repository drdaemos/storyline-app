"""Tests for the bounded memory of recent keys."""

import pytest

from storyline.web.recent_keys import RecentKeys


def test_a_key_is_claimed_once_until_it_is_released() -> None:
    keys: RecentKeys[str] = RecentKeys()

    assert keys.claim("a") is True
    assert keys.claim("a") is False
    keys.release("a")
    assert keys.claim("a") is True


def test_the_oldest_key_is_forgotten_beyond_the_capacity() -> None:
    keys: RecentKeys[str] = RecentKeys(capacity=2)
    keys.claim("a")
    keys.claim("b")
    keys.claim("c")

    assert keys.claim("b") is False
    assert keys.claim("c") is False
    assert keys.claim("a") is True


def test_releasing_an_unknown_key_changes_nothing() -> None:
    keys: RecentKeys[str] = RecentKeys()
    keys.release("nothing")

    assert keys.claim("nothing") is True


def test_the_capacity_must_be_positive() -> None:
    with pytest.raises(ValueError):
        RecentKeys(capacity=0)
