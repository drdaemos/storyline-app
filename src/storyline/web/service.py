"""What a signed-in user can do with their stories, independent of HTTP."""

import asyncio
from collections import OrderedDict

from storyline.agent import DEFAULT_MODEL_NAME, ModelCatalog, ModelNameError
from storyline.presets import BUNDLED_PRESETS, DEFAULT_PRESET_ID, PresetCatalog, PresetError, setup_for
from storyline.registry import MECHANICS
from storyline.web.errors import InvalidRequestError, LoreFileNotFoundError
from storyline.web.recent_keys import RecentKeys
from storyline.web.room_host import RoomHost, RoomSubscription
from storyline.web.schemas import LoreList, LoreSummary, ModelInfo, ModelList, PresetInfo, PresetList, StoryList
from storyline.web.user_workspaces import UserWorkspaces
from storyline.workspace import LoreEditError, ReactionKind, StoryLibrary, StorySelectionError

_MAX_PROMPT_ID_USERS = 1024
_PROMPT_IDS_PER_USER = 256


class StoryService:
    """The room operations for one user at a time: every call names the user, and reaches only that user's stories."""

    def __init__(
        self,
        *,
        workspaces: UserWorkspaces,
        rooms: RoomHost,
        presets: PresetCatalog = BUNDLED_PRESETS,
        model_catalog: ModelCatalog | None = None,
    ) -> None:
        self._workspaces = workspaces
        self._rooms = rooms
        self._presets = presets
        self._model_catalog = model_catalog or ModelCatalog(default_model_name=DEFAULT_MODEL_NAME)
        self._prompt_ids: OrderedDict[str, RecentKeys[tuple[str, str]]] = OrderedDict()
        self._in_flight_prompts: dict[tuple[str, str, str], asyncio.Future[None]] = {}

    def _keys_for(self, user_id: str) -> RecentKeys[tuple[str, str]]:
        keys = self._prompt_ids.get(user_id)
        if keys is None:
            keys = self._prompt_ids[user_id] = RecentKeys(capacity=_PROMPT_IDS_PER_USER)
            if len(self._prompt_ids) > _MAX_PROMPT_ID_USERS:
                self._prompt_ids.popitem(last=False)
        else:
            self._prompt_ids.move_to_end(user_id)
        return keys

    def list_presets(self) -> PresetList:
        return PresetList(presets=[PresetInfo(id=preset.id, title=preset.title, description=preset.description) for preset in self._presets.summaries()])

    async def list_models(self) -> ModelList:
        result = await self._model_catalog.list_models()
        return ModelList(
            provider=result.provider,
            models=[
                ModelInfo(id=entry.id, label=entry.label, provider=entry.provider, context_length=entry.context_length)
                for entry in result.models
            ],
            error=result.error,
        )

    async def list_stories(self, user_id: str) -> StoryList:
        workspace = self._workspaces.workspace_for(user_id)
        stories = await workspace.list_stories()
        active = await workspace.read_active_story()
        return StoryList(stories=list(stories), active=active if active in stories else None)

    async def create_story(self, user_id: str, name: str, preset: str | None = None) -> str:
        try:
            setup = setup_for(self._presets.get(preset or DEFAULT_PRESET_ID), MECHANICS)
        except PresetError as error:
            raise InvalidRequestError(str(error)) from error
        library = StoryLibrary(self._workspaces.workspace_for(user_id))
        try:
            story = await library.create(name=name, setup=setup)
        except StorySelectionError as error:
            raise InvalidRequestError(str(error)) from error
        return story.name

    async def open_story(self, user_id: str, story: str) -> RoomSubscription:
        return await self._rooms.subscribe(user_id, story)

    async def send_prompt(self, user_id: str, story: str, text: str, prompt_id: str | None = None) -> None:
        """Send a prompt; one that carries the id of a prompt this story already took is not sent again."""
        if not text.strip():
            raise InvalidRequestError("The prompt is empty.")
        if prompt_id is None:
            async with self._rooms.use(user_id, story) as room:
                await room.send_prompt(text)
            return

        in_flight_key = (user_id, story, prompt_id)
        in_flight = self._in_flight_prompts.get(in_flight_key)
        if in_flight is not None:
            await asyncio.shield(in_flight)
            return

        user_keys = self._keys_for(user_id)
        subkey = (story, prompt_id)
        if subkey in user_keys:
            user_keys.claim(subkey)
            return

        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._in_flight_prompts[in_flight_key] = future
        try:
            async with self._rooms.use(user_id, story) as room:
                await room.send_prompt(text)
            user_keys.claim(subkey)
            if not future.done():
                future.set_result(None)
        except BaseException as error:
            if not future.done():
                future.set_exception(error)
                future.exception()
            raise
        finally:
            self._in_flight_prompts.pop(in_flight_key, None)

    async def interrupt(self, user_id: str, story: str) -> None:
        async with self._rooms.use(user_id, story) as room:
            room.interrupt()

    async def set_model(self, user_id: str, story: str, model_name: str) -> None:
        name = model_name.strip()
        if not name:
            raise InvalidRequestError("The model name is empty.")
        async with self._rooms.use(user_id, story) as room:
            try:
                await room.set_model(name)
            except ModelNameError as error:
                raise InvalidRequestError(str(error)) from error

    async def set_review_model(self, user_id: str, story: str, model_name: str | None) -> None:
        name = (model_name or "").strip() or None
        async with self._rooms.use(user_id, story) as room:
            try:
                await room.set_review_model(name)
            except ModelNameError as error:
                raise InvalidRequestError(str(error)) from error

    async def undo_last_turn(self, user_id: str, story: str) -> bool:
        async with self._rooms.use(user_id, story) as room:
            return await room.undo_last_turn()

    async def clear_conversation(self, user_id: str, story: str) -> None:
        async with self._rooms.use(user_id, story) as room:
            await room.clear_conversation()

    async def react(self, user_id: str, story: str, reaction: ReactionKind) -> None:
        async with self._rooms.use(user_id, story) as room:
            await room.react(reaction)

    async def read_script(self, user_id: str, story: str) -> str:
        async with self._rooms.use(user_id, story) as room:
            return await room.read_script()

    async def list_lore(self, user_id: str, story: str) -> LoreList:
        async with self._rooms.use(user_id, story) as room:
            files = await room.list_lore()
        return LoreList(files=[LoreSummary(filename=file.filename, summary=file.summary, keywords=file.keywords, sealed=file.sealed) for file in files])

    async def read_lore(self, user_id: str, story: str, filename: str) -> str:
        async with self._rooms.use(user_id, story) as room:
            try:
                return await room.read_lore(filename)
            except LoreEditError as error:
                raise LoreFileNotFoundError(str(error)) from error
