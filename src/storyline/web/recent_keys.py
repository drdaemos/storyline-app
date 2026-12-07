"""A bounded memory of keys seen lately, to take a retried request only once."""

from collections import OrderedDict
from collections.abc import Hashable

DEFAULT_CAPACITY = 2048


class RecentKeys[K: Hashable]:
    """Remembers the latest ``capacity`` keys it was given; the oldest is forgotten first."""

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        if capacity < 1:
            raise ValueError("The capacity must be at least 1.")
        self._capacity = capacity
        self._keys: OrderedDict[K, None] = OrderedDict()

    def __contains__(self, key: K) -> bool:
        return key in self._keys

    def claim(self, key: K) -> bool:
        """Remember ``key``; False when it was already remembered."""
        if key in self._keys:
            self._keys.move_to_end(key)
            return False
        self._keys[key] = None
        if len(self._keys) > self._capacity:
            self._keys.popitem(last=False)
        return True

    def release(self, key: K) -> None:
        """Forget ``key``, so it can be claimed again (the request it stood for failed)."""
        self._keys.pop(key, None)
