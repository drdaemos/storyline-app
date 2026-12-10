"""Filesystem adapter for a workspace that holds many stories, one directory each."""

import asyncio
import re
import shutil
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from pydantic import BaseModel, ValidationError

from storyline.workspace.atomic_file import atomic_write
from storyline.workspace.contracts import StorySelectionError, StorySetup, TasteProfileError
from storyline.workspace.file_story import SETUP_FILENAME, FileStory
from storyline.workspace.taste import TASTE_FILENAME, checked_taste

STATE_DIRECTORY = ".storyline"
STATE_FILENAME = "state.json"
INVALID_STORY_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
MAX_STORY_NAME_LENGTH = 100
RESERVED_STORY_NAME = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])\s*(\..*)?$", re.IGNORECASE)
"""Windows device names, which it treats as devices whatever the extension: ``CON``, ``nul.txt``, ``COM1``."""


class WorkspaceState(BaseModel):
    """Workspace-level settings persisted between sessions."""

    active_story: str | None = None


@dataclass
class FileWorkspace:
    """A local directory whose visible subdirectories are story packages."""

    root: Path
    _write_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)

    @property
    def state_path(self) -> Path:
        """Return the location of the workspace-level state file."""
        return self.root / STATE_DIRECTORY / STATE_FILENAME

    @property
    def taste_path(self) -> Path:
        """Return the location of the user's taste profile, shared by every story here."""
        return self.root / TASTE_FILENAME

    async def list_stories(self) -> tuple[str, ...]:
        """Return the names of every story directory, sorted."""
        return await asyncio.to_thread(self._list_stories)

    async def create_story(self, *, name: str, setup: StorySetup | None = None) -> FileStory:
        """Create a new story directory, optionally writing its initial setup atomically."""
        async with self._write_lock:
            return await asyncio.to_thread(self._create_story, name, setup)

    async def open_story(self, *, name: str) -> FileStory:
        """Open an existing story directory."""
        if name not in await self.list_stories():
            raise StorySelectionError(f"There is no story named {name!r}.")
        return FileStory(root=self.root / name, taste_path=self.taste_path)

    async def read_active_story(self) -> str | None:
        """Return the story that was active last; unreadable state is treated as no record."""
        return await asyncio.to_thread(self._read_active_story)

    async def write_active_story(self, *, name: str) -> None:
        """Record the story that is active now."""
        state = WorkspaceState(active_story=name).model_dump_json().encode("utf-8")
        async with self._write_lock:
            await asyncio.to_thread(partial(atomic_write, self.state_path, state))

    async def read_taste(self) -> str:
        """Return the user's taste profile; empty before it is written."""
        return await asyncio.to_thread(self._read_taste)

    def _read_taste(self) -> str:
        if not self.taste_path.is_file():
            return ""
        try:
            return self.taste_path.read_text(encoding="utf-8")
        except (FileNotFoundError, IsADirectoryError):
            return ""

    async def write_taste(self, *, content: str) -> None:
        """Replace the user's taste profile for this workspace."""
        encoded = checked_taste(content).encode("utf-8")

        def write() -> None:
            if self.taste_path.exists() and not self.taste_path.is_file():
                raise TasteProfileError("The workspace's taste.md path is not a regular file.")
            atomic_write(self.taste_path, encoded)

        async with self._write_lock:
            await asyncio.to_thread(write)


    def _list_stories(self) -> tuple[str, ...]:
        if not self.root.is_dir():
            return ()
        root_resolved = self.root.resolve()
        return tuple(
            sorted(
                path.name
                for path in self.root.iterdir()
                if not path.is_symlink() and path.is_dir() and not path.name.startswith(".") and path.resolve().is_relative_to(root_resolved)
            )
        )

    def _create_story(self, name: str, setup: StorySetup | None = None) -> FileStory:
        path = self.root / _valid_story_name(name)
        try:
            path.mkdir(parents=True)
        except FileExistsError as error:
            raise StorySelectionError(f"A story named {path.name!r} already exists.") from error
        if setup is not None:
            try:
                atomic_write(path / SETUP_FILENAME, setup.model_dump_json(indent=2).encode("utf-8"))
            except BaseException:
                shutil.rmtree(path, ignore_errors=True)
                raise
        return FileStory(root=path, taste_path=self.taste_path)

    def _read_active_story(self) -> str | None:
        try:
            return WorkspaceState.model_validate_json(self.state_path.read_bytes()).active_story
        except (FileNotFoundError, ValidationError):
            return None


def _valid_story_name(name: str) -> str:
    """Return ``name`` if it can be used as a single, visible directory name on every platform."""
    stripped = name.strip()
    if not stripped or stripped.startswith(".") or stripped.endswith(".") or INVALID_STORY_NAME.search(stripped) is not None:
        raise StorySelectionError('Story names must not be empty, start or end with a dot, or contain \\ / : * ? " < > |.')
    if len(stripped) > MAX_STORY_NAME_LENGTH:
        raise StorySelectionError(f"Story names must be at most {MAX_STORY_NAME_LENGTH} characters long.")
    if RESERVED_STORY_NAME.match(stripped) is not None:
        raise StorySelectionError(f"{stripped!r} is reserved by Windows and cannot be used as a story name.")
    if stripped.lower() == TASTE_FILENAME.lower():
        raise StorySelectionError(f"{TASTE_FILENAME!r} is reserved for the workspace's taste profile and cannot be used as a story name.")
    return stripped
