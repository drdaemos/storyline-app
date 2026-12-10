"""The rooms a server process has open, and who is watching them."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from pydantic_ai import Agent
from pydantic_ai.models import Model

from storyline.room import RoomEvent, RoomSnapshot, StoryRoom
from storyline.web.errors import StoryNotFoundError, StoryUnavailableError
from storyline.web.user_workspaces import UserWorkspaces
from storyline.workspace import Story, StoryLibrary, StorySelectionError, StorySetupError

logger = logging.getLogger(__name__)

SHUTDOWN_GRACE_SECONDS = 5.0
SUBSCRIPTION_QUEUE_MAXSIZE = 1024

type RoomKey = tuple[str, str]
"""A user id and a story name."""


class SubscriptionClosedError(Exception):
    """Raised by ``RoomSubscription.next_event`` once the subscription has ended."""


class RoomSubscription:
    """A room's snapshot and every event after it: nothing lost, nothing repeated.

    Events wait in a bounded queue so a stalled reader cannot grow server memory without bound; if a reader falls
    further behind than the queue holds, the subscription ends and the client reconnects with a fresh snapshot.
    """

    def __init__(self, *, snapshot: RoomSnapshot, events: asyncio.Queue[RoomEvent | None], detach: Callable[[], None]) -> None:
        self.snapshot = snapshot
        self._events = events
        self._detach = detach
        self._detached = False
        self._ended = False

    async def next_event(self, *, timeout: float | None = None) -> RoomEvent | None:
        """Return the next event, or ``None`` if none arrived within ``timeout`` seconds."""
        if self._ended and self._events.empty():
            raise SubscriptionClosedError
        try:
            event = await asyncio.wait_for(self._events.get(), timeout)
        except TimeoutError:
            if self._ended:
                raise SubscriptionClosedError from None
            return None
        if event is None:
            self._ended = True
            raise SubscriptionClosedError
        return event

    def push(self, event: RoomEvent) -> bool:
        """Enqueue ``event`` for the reader; return False and end the subscription if the reader fell too far behind."""
        if self._ended or self._detached:
            return False
        try:
            self._events.put_nowait(event)
            return True
        except asyncio.QueueFull:
            logger.warning("Dropping slow SSE subscriber whose event queue reached %d events.", self._events.maxsize)
            self.end()
            return False

    def end(self) -> None:
        """Make the reader stop once it has read what was already sent (or immediately if the queue is full)."""
        if self._ended:
            return
        self._ended = True
        try:
            self._events.put_nowait(None)
        except asyncio.QueueFull:
            pass

    def close(self) -> None:
        """Stop receiving events and let the room go if no one else needs it."""
        if not self._detached:
            self._detached = True
            self._detach()


@dataclass
class _OpenRoom:
    key: RoomKey
    room: StoryRoom
    holders: int = 0
    """Subscriptions and operations currently using the room."""
    subscriptions: set[RoomSubscription] = field(default_factory=set)
    watcher: asyncio.Task[None] | None = None
    """Waits for a running turn to end when nobody else holds the room."""


class RoomHost:
    """Opens each (user, story) room on first use and releases it when it is idle and unwatched.

    A room with a running turn stays open with no one watching, so closing a browser tab does not stop the writer.
    """

    def __init__(
        self,
        *,
        workspaces: UserWorkspaces,
        agent: Agent[Story, str],
        default_model_name: str,
        model: Model | str | None = None,
        queue_maxsize: int | None = None,
    ) -> None:
        self._workspaces = workspaces
        self._agent = agent
        self._default_model_name = default_model_name
        self._model = model
        self._queue_maxsize = SUBSCRIPTION_QUEUE_MAXSIZE if queue_maxsize is None else queue_maxsize
        self._rooms: dict[RoomKey, _OpenRoom] = {}
        self._key_locks: dict[RoomKey, asyncio.Lock] = {}

    @property
    def open_rooms(self) -> int:
        """How many rooms are open now."""
        return len(self._rooms)

    def is_open(self, user_id: str, story_name: str) -> bool:
        """Return whether ``(user_id, story_name)`` currently has an open room."""
        return (user_id, story_name) in self._rooms

    def _lock_for(self, key: RoomKey) -> asyncio.Lock:
        lock = self._key_locks.get(key)
        if lock is None:
            lock = self._key_locks[key] = asyncio.Lock()
        return lock

    def _prune_lock(self, key: RoomKey) -> None:
        lock = self._key_locks.get(key)
        if lock is not None and not lock.locked() and key not in self._rooms:
            self._key_locks.pop(key, None)

    async def subscribe(self, user_id: str, story_name: str) -> RoomSubscription:
        """Open the story as the user's active one and return its current snapshot with the events that follow it."""
        key = (user_id, story_name)
        async with self._lock_for(key):
            opened = await self._hold(user_id, story_name, remember_as_active=True)
            events: asyncio.Queue[RoomEvent | None] = asyncio.Queue(maxsize=self._queue_maxsize)
            subscription_ref: list[RoomSubscription] = []

            async def deliver(event: RoomEvent) -> None:
                if subscription_ref and not subscription_ref[0].push(event):
                    remove_listener()

            # No await between taking the snapshot and attaching the listener, so no event falls between them.
            remove_listener = opened.room.add_listener(deliver)
            snapshot = opened.room.snapshot()

            def detach() -> None:
                remove_listener()
                opened.subscriptions.discard(subscription)
                self._release_hold(opened)

            subscription = RoomSubscription(snapshot=snapshot, events=events, detach=detach)
            subscription_ref.append(subscription)
            opened.subscriptions.add(subscription)
            return subscription

    @asynccontextmanager
    async def use(self, user_id: str, story_name: str) -> AsyncIterator[StoryRoom]:
        """Hold the user's room for the story while an operation runs on it."""
        key = (user_id, story_name)
        async with self._lock_for(key):
            opened = await self._hold(user_id, story_name, remember_as_active=False)
        try:
            yield opened.room
        finally:
            self._release_hold(opened)

    async def wait_until_idle(self) -> None:
        """Return once no open room has a turn running and the rooms nobody holds have been released."""
        rooms = list(self._rooms.values())
        await asyncio.gather(*(opened.room.wait_until_idle() for opened in rooms))
        watchers = [opened.watcher for opened in rooms if opened.watcher is not None]
        await asyncio.gather(*watchers, return_exceptions=True)

    async def shutdown(self, *, grace_seconds: float = SHUTDOWN_GRACE_SECONDS) -> None:
        """Interrupt running turns and give them a moment to save their work, then end every subscription."""
        rooms = list(self._rooms.values())
        for opened in rooms:
            opened.room.interrupt()
        try:
            await asyncio.wait_for(self.wait_until_idle(), grace_seconds)
        except TimeoutError:
            logger.warning("Some turns were still running %.1f seconds after shutdown began.", grace_seconds)
        watchers: list[asyncio.Task[None]] = []
        for opened in rooms:
            for subscription in tuple(opened.subscriptions):
                subscription.end()
            if opened.watcher is not None:
                opened.watcher.cancel()
                watchers.append(opened.watcher)
        if watchers:
            await asyncio.gather(*watchers, return_exceptions=True)

    async def _hold(self, user_id: str, story_name: str, *, remember_as_active: bool) -> _OpenRoom:
        """Return the open room, opening it if needed, with one more holder on it. Callers hold the key lock."""
        key = (user_id, story_name)
        opened = self._rooms.get(key)
        if opened is None:
            story = await self._open_story(user_id, story_name, remember_as_active=remember_as_active)
            try:
                room = await StoryRoom.open(story=story, agent=self._agent, default_model_name=self._default_model_name, model=self._model)
            except StorySetupError as error:
                raise StoryUnavailableError(str(error)) from error
            opened = self._rooms[key] = _OpenRoom(key=key, room=room)
        elif remember_as_active:
            workspace = self._workspaces.workspace_for(user_id)
            await workspace.write_active_story(name=opened.room.story.name)
        opened.holders += 1
        return opened

    async def _open_story(self, user_id: str, story_name: str, *, remember_as_active: bool) -> Story:
        workspace = self._workspaces.workspace_for(user_id)
        try:
            if remember_as_active:
                return await StoryLibrary(workspace).switch(name=story_name)
            return await workspace.open_story(name=story_name)
        except StorySelectionError as error:
            raise StoryNotFoundError(str(error)) from error

    def _release_hold(self, opened: _OpenRoom) -> None:
        opened.holders -= 1
        if opened.holders > 0 or self._rooms.get(opened.key) is not opened:
            return
        if not opened.room.busy:
            del self._rooms[opened.key]
            self._prune_lock(opened.key)
        elif opened.watcher is None:
            opened.watcher = asyncio.get_running_loop().create_task(self._release_when_idle(opened))

    async def _release_when_idle(self, opened: _OpenRoom) -> None:
        try:
            while opened.room.busy:
                await opened.room.wait_until_idle()
        finally:
            opened.watcher = None
        if opened.holders == 0 and not opened.room.busy and self._rooms.get(opened.key) is opened:
            del self._rooms[opened.key]
            self._prune_lock(opened.key)
