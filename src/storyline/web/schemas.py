"""JSON bodies of the HTTP API."""

from pydantic import BaseModel, ConfigDict, Field

from storyline.workspace import ReactionKind

PROMPT_ID_MAX_LENGTH = 64


class CreateStoryRequest(BaseModel):
    name: str
    preset: str | None = None
    """The id of the preset to create the story as; the default preset when omitted."""


class PresetInfo(BaseModel):
    id: str
    title: str
    description: str


class PresetList(BaseModel):
    presets: list[PresetInfo]
    """Every preset a story can be created as, the default first."""


class StoryCreated(BaseModel):
    name: str


class StoryList(BaseModel):
    stories: list[str]
    active: str | None
    """The story opened last, if it still exists."""


class PromptRequest(BaseModel):
    text: str
    prompt_id: str | None = Field(default=None, min_length=1, max_length=PROMPT_ID_MAX_LENGTH)
    """Chosen by the client and sent again with every retry of the same prompt, so a retry is taken only once."""


class Accepted(BaseModel):
    """An empty JSON object: the request was taken and its effects arrive on the events stream."""


class ModelChoice(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    model_name: str


class ReactionRequest(BaseModel):
    reaction: ReactionKind
    """How the writer's latest turn landed: ``liked`` or ``flat``."""


class UndoResult(BaseModel):
    undone: bool


class ScriptText(BaseModel):
    text: str


class LoreSummary(BaseModel):
    filename: str
    summary: str | None
    keywords: str | None
    sealed: bool = False


class LoreList(BaseModel):
    files: list[LoreSummary]


class LoreText(BaseModel):
    filename: str
    text: str
