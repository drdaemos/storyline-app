"""The registry of every mechanic Storyline has.

It sits above ``storyline.mechanics`` and ``storyline.agent`` because the review and reader mechanics run agents
that the agent layer builds. Code below this module takes the registry as an argument; the interfaces, the room and
the evals pass ``MECHANICS``.
"""

from collections.abc import Callable, Mapping
from types import MappingProxyType

from pydantic_ai.models import Model

from storyline.agent.reader import StoryReader
from storyline.agent.reviewer import StoryReviewer
from storyline.mechanics import CastMechanic, ClocksMechanic, Mechanic, OracleMechanic, PersonaMechanic, ReaderMechanic, ReviewMechanic, SealedMechanic
from storyline.presets import BUNDLED_PRESETS, PresetCatalog


def build_mechanics(
    *,
    review_model_resolver: Callable[[str], Model | str] | None = None,
    presets: PresetCatalog = BUNDLED_PRESETS,
) -> Mapping[str, Mechanic]:
    """Return one instance of every mechanic by id; a new mechanic is added here.

    The reviewer resolves a story's mechanics against the registry it belongs to. ``review_model_resolver`` turns the
    model name in ``STORYLINE_REVIEW_MODEL`` into a model for the reviewer and the reader; None resolves it as the writer's models are.
    Replaced in tests.
    """
    registry: dict[str, Mechanic] = {}
    view: Mapping[str, Mechanic] = MappingProxyType(registry)
    reviewer = StoryReviewer(view, review_model_resolver, presets=presets)
    mechanics = (SealedMechanic(), PersonaMechanic(), CastMechanic(), ClocksMechanic(), OracleMechanic(), ReviewMechanic(reviewer), ReaderMechanic(StoryReader(review_model_resolver)))
    registry.update((mechanic.id, mechanic) for mechanic in mechanics)
    return view


MECHANICS: Mapping[str, Mechanic] = build_mechanics()
"""Every mechanic by id."""

__all__ = ("MECHANICS", "build_mechanics")
