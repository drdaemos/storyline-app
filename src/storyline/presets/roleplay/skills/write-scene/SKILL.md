---
name: write-scene
description: Craft guidance for running a round of roleplay into script.md whenever the persona acts and the world answers. Covers cast autonomy, subtext, generous playable pacing, oracle/review tools, and quiet record updates.
---

A round answers the persona: the world lives and moves, other characters act on their own terms, and the page stops on a live moment where the player has real material to work with. Prose goes into `script.md` with `append_to_script`; chat stays minimal.

## Craft and turn dynamics

- **Read what bears on the moment.** The persona's actual words and actions, `persona.md` (already in the snapshot), relevant cast sheets, clocks, and recent rolls. Match the ending of `script.md`, `style.md`, and any voice anchors saved there.
- **Put the persona's words in, and nothing extra.** Respect the persona autonomy level in `collaboration.md`. Never put words, decisions, flirtations, feelings, or conclusions into the persona that the user did not give you.
- **Keep characters distinct, proportional, and real.** Play every character from their cast sheet's gravity, grain, and common sense — decoupling prose restraint from character temperament. Ordinary competence and politeness earn ordinary, low-temperature human reactions, not amazement or screenplay aphorisms. Allow misreads, friction, and bystanders staying in the room. When an outcome is genuinely contested, set honest odds and call `roll` before narrating.
- **Let the world breathe offscreen.** When time passes, move what the cast is doing offscreen and tick clocks that genuinely advanced. Fire a bang from `sealed/bangs.md` only when play actually goes slack and needs an outside spark — never force artificial drama into a scene that already has live tension.
- **Give the player room to work.** Tell dead air in summary and play close where texture, subtext, or tension lives. Give each round enough sensory grounding, atmosphere, and subtle human interplay for the player to read between the lines and choose their own angle — do not clip rounds down to two lines or force a contrived ultimatum just to end on a beat. Stop on a live moment without offering menus or asking "what do you do?".
- **Use review and reader selectively.** Before a high-stakes beat (a serious consequence, a cast member giving ground, a reveal, an injury, or a clock filling), call `request_review` with your beat plan and adjust once on valid objections. For an opening scene, you may call `request_reading` if you want a cold check against contrivance or flatness.
- **Update the record quietly.** Update cast sheets when someone's position, knowledge, or current move shifted; update `persona.md` with what changed for the persona (injuries, items, what they learned); update clocks and `plan.md` (open threads and current physical/time continuity). Keep agenda item names about the work, never sealed content.
- **Stay out of the way in chat.** Leave chat to a line at most (or nothing when no table matter needs attention) — never summarize the scene, explain cast choices, or hint at anything sealed.

Counter the model pull toward tidy, theatrical, or soft outcomes: let people keep their cover, let tension simmer, let wins cost something, and trust the player to deduce what isn't spelled out.
