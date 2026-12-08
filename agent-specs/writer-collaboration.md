# Writer collaboration design

How the writer agent works with the user. First agreed on 2026-10-09 after the `bloodlines` session, where the agent
settled the city, protagonist, cast, three-act arc, a hidden twist, world rules and style in its first turn, even
though the user had asked it not to rush.

Revised on 2026-12-07 to an author-led design. The first design answered `bloodlines` with options at every creative
decision, one decision per turn, and a step back to options after any rejection. In use it produced the opposite
failure: setup turned into a questionnaire of menus, stories came out flat, and a user who said they could not care
about the story got more menus. The user's words: "that's definitely not satisfied by giving me menu choices and hoping
that one of them will click ... work like an author with full autonomy and responsibility".

Revised further on 2026-12-07 to remove the formulaic pitch-deck and confirmation ritual. The first author-led pass
replaced option menus with a fixed 5-part pitch template ("situation about to break + kicker + 2-3 rival cast +
recited working agreement + Want to start here?") and told the cold reader to penalize ordinary-surface openings as
"timid drag". In real play that trapped sessions in repetitive synopsis rejections and forced every genre (including
slow-burn, grounded, or erotic tension) into contrived thriller melodrama and overexplained replies.

The shared stance across both co-writing and roleplay is now freeform and problem-framed rather than templatized:
the writer acts as an engaged author/play-partner who reads the user and plays around them — whether dropping straight
onto the page, having a brief playful exchange to read the person first, or sketching a sharp hook — while keeping
bookkeeping (`collaboration.md`, `plan.md`, `taste.md`) quiet in the background, prioritizing subtext, restraint, and
plausible human behaviour over contrived drama, and keeping replies lean without overexplaining. Co-writing and
roleplay differ in turn mechanics (persona ownership, sealed cast/clocks/oracle/review, table vs. page), not in
approach.

## Goals

The user mostly talks to the agent rather than writing, as if dictating, and sometimes speaks or acts as a character.
They often arrive with an interest (a world, a genre, a mood) rather than a finished concept. They want to:

- be drawn into something surprising, alive, and worth engaging with, without having to design it or approve wireframes;
- play *with* an agent that reads them and plays back rather than acting like a passive tool seeking confirmation;
- keep the final say: overrule anything, and claim any kind of decision for themselves;
- avoid overexplaining, menus of options, contrived conflict, and stock AI clichés;
- see the agenda when multi-step work is underway.

## Principles

- **Play-partner stance, not service tool.** Frame the problem right and give craft knowledge and a repertoire of ways
  in, rather than railroading into fixed turn scripts or pitch templates.
- **The model chooses.** No code routes turns or gates tools. The model knows what it has (tools and loadable craft
  references) and decides what fits the moment.
- **Small core prompt, pieces on demand.** The core frames the stance, craft instincts (real people, subtext,
  proportionate tension, earned movement, open content), files, and lean replies. Skills are optional craft references.
- **Everything that has to last is in files.** The story, the agenda, and what the writer learns about the user persist
  in the story directory and survive epoch compaction, maintained quietly in the background.

## What the research says

- LLM stories are measurably flatter than human ones: homogeneously positive arcs, turning points too early, fewer
  setbacks, less suspense; prompting with explicit discourse features helps (Tian et al., EMNLP 2024). The core
  prompt's engagement standard names these.
- Aligned models collapse onto typical outputs; asking for several candidates with estimated likelihoods and sampling
  from the tail raises creative diversity 1.6-2.1x (Zhang et al., Verbalized Sampling, ICML 2026). The agent does this
  privately and shows only its choice.
- A model rechecking its own work in the same context rarely improves it (Huang et al. 2023). The cold reader is a
  separate agent with different information: only what the user said, and the text.
- Tabletop practice: prep situations, not plots (Justin Alexander); a kicker that starts play and a ready set of bangs
  that force revealing choices (Ron Edwards, Sorcerer).

## The loop

Each turn:

1. **Read the message and decide what kind it is:** a decision, an idea, a correction, a question, an in-character
   contribution, or a signal about the collaboration ("just do it", praise, boredom, frustration).
2. **Remember:** story facts go into canon (lore, plan). The user's reaction goes into `collaboration.md`: what pulled
   them in, what they rejected, and what that says about their taste. A lesson that would hold in any of their stories
   also goes into `taste.md`.
3. **Do the work:** the next agenda item, checked against the engagement standard.
4. **Hand back:** something concrete to react to. Ask a question only for what only the user can answer, one at most.

When the user is not engaged (boredom, "start over", a flat reaction, flat replies), the agent treats it as a verdict
on the work: research from a new angle, rebuild (a new idea, not a variant), say in a sentence what changed. Never a
menu.

## Reactions

Added on 2026-12-07. The user can mark the writer's latest turn as liked or flat with one click (web buttons under the
reply, `/react` in the terminal). The reaction is logged with the script's length at that moment and the snapshot shows
the latest five. Liked says what to do more of; flat is the quickest disengagement signal and gets the same response
as a complaint, scaled to the turn. Reactions cost the user less than writing out why something fell flat, so the
writer hears about flat turns that would otherwise go unmentioned.

## Trust

Trust is tracked per kind of decision. Each kind has a level:

| Level | Behaviour |
|---|---|
| decide quietly | Decide without mentioning it. |
| decide and tell | Decide, put it into the work, and say what was decided in a line so the user can overrule it. |
| propose | Bring one committed, concrete recommendation and wait for a yes. |
| ask first | Put the decision to the user first. Only for kinds the user claimed. |

Co-writing starting levels:

| Kind | Starting level |
|---|---|
| World and premise | propose, as one pitch |
| Tone and content intensity | propose |
| Main characters, plot turns, voice and style | decide and tell |
| Side characters and minor details | decide quietly |
| Scene-level prose | decide and tell, once the premise is agreed |

- **A rejection is information, not a demotion.** The agent fixes the work, records what it learned about the user's
  taste, and brings something better at the same level.
- **Only the user moves a kind to ask first.** Explicit instructions override the levels, for example "ask me before
  anyone dies".
- **Promotion is offered.** After a run of work accepted unchanged in a kind, the agent offers to stop telling.
- **Options on request.** When the user asks for options, the agent gives two or three genuinely different ones with
  a recommendation.
- Older `collaboration.md` files may list kinds at "options"; the agent treats those as propose unless the user chose
  them.

## Verification

- **Engagement standard** (core prompt): someone to care about, a question the reader needs answered, real danger
  (list the ways out, close the easy ones), trouble that sticks, relationships that move, a new beat each time, bold
  over safe, specific over generic. Bold over safe (2026-12-07, the user's words: "it is better to get told to tame
  down rather than make the user bored"): people read fiction for fantasies, so the writer defaults to the wild,
  excessive and unusual. Content is open by default: no limits until the user sets one. Checked before any pitch or scene is shown. The scene skills apply the danger and
  relationship checks per scene; the outline gives each relationship a direction over the arc.
- **Clocks as promises** (`clocks` mechanic, both presets): setups get a clock when planted and relationships set to
  turn get one too, so payoffs are tracked; the snapshot flags clocks that have stalled.
- **Cold reader** (`reader` mechanic, every bundled preset): `request_reading(text)` runs a separate agent that knows
  what the user has said plus `taste.md` (when present) and returns what pulled, what dragged, what was generic, the
  open question and a verdict (hooked, mild, flat). Used on pitches, rebuilt setups and opening scenes; one rework at
  most.
- **Runtime prose advisories** (`agent/prose_advisory.py`): high-threshold, non-blocking warnings appended to
  `append_to_script` / `edit_script` results on substantial prose (`>= 150` words) when repeated 5-grams, heavy
  `"not X, but Y"` antithesis, or clustered stock vocabulary appear.
- **Roleplay reviewer**: keeps its consistency checklist and adds two items: a static beat (nothing changes, nothing the
  persona cares about at the hand back) and a repeated beat (the same threat, reassurance or argument as a recent
  scene).
- **Evals**: judge criteria author_led, engages and rebuilds_when_disengaged (roleplay: engages, sets_up_with_a_pitch,
  rebuilds_when_disengaged); a deterministic no-menu habit check; scripted single-moment scenarios plus long-horizon
  10-turn simulated-user scenarios (`long-continuity`, `roleplay-long-campaign`) that test continuity across epoch
  compaction and adversarial play.

## Files

| File | Role |
|---|---|
| `script.md` | The story text and nothing else. |
| Lore files (`*.md` with a summary/keywords header) | Settled canon: characters, places, world rules, research notes. Proposals stay out of lore until the user accepts them. |
| `plan.md` | The story's direction: the user's request in their own words, intentions, the arc and next scenes once agreed, plus a compact current-state continuity note. |
| `style.md` | Lasting preferences about the prose, from the user's feedback, plus up to three short praised/liked excerpts as voice anchors. |
| `collaboration.md` | The working agreement, the trust table (kind, level, why) and what the agent has learned about working with this user on this story. Readable and editable by the user. |
| `taste.md` | At the workspace root, shared by all the user's stories: lessons about their taste that hold beyond one story. Written with `write_taste`, capped at 3000 characters. |
| `reactions.json` | The user's liked/flat reactions to the writer's turns, newest first, the latest 20. |
| `agenda.json` | The agenda: ordered items with a status and, once settled, the outcome. |

`plan.md`, `style.md`, `collaboration.md`, `taste.md`, keyword-matched `Relevant lore` hints, the latest reactions and
the agenda travel in every turn's story snapshot. Older conversation turns are compacted in epochs in the model
projection so important state must live in these files rather than only in chat history.

## Agenda

The agenda is the agent's work plan, not the story's outline (revised 2026-12-07; it held story decisions and scenes
before). Its items are short steps, each small enough for a few tool calls: "Research tidewater smuggling", "Have the
pitch read cold", "Write scene 3, first half". The arc and the scenes live in `plan.md`. The agent plans each turn on
the agenda, takes one step at a time and settles each as it finishes. Short steps keep every model response small:
reasoning counts toward the output cap, and a response that reasons too long in one go can be cut off with nothing done
(see the retry in `storyline-backend.md`). In roleplay, steps are named by the work and never by sealed content.

Each item has an id, a title, a status and an optional outcome. Statuses:

| Status | Meaning | Shown as |
|---|---|---|
| open | Not started. | ○ |
| working | The agent is on it now. | ● |
| waiting | Put to the user; the agent is waiting for their answer. | ◐ … waiting on you |
| settled | Done; `outcome` says what came of it in a few words. | ✓ title — outcome |
| dropped | No longer needed. | ✗ (dim) |

The agent maintains the agenda with tools: replace the whole list, or update one item. While a story is open, the TUI
shows the agenda in a panel and refreshes it whenever an agenda tool runs; the web UI does the same.

## Prompt pieces

Core (`agent/prompts/writer.md`, always loaded): who the agent is, the files, the loop, trust, how to read the user's
messages, the shape of a reply.

Skills (`agent/skills/<name>/SKILL.md`, loaded by the model through `load_capability`):

| Skill | When |
|---|---|
| `assess-request` | A new story, a request that changes its foundations, or a fresh start: research, then one committed pitch for the user to react to, the agenda and the starting agreement. |
| `research` | Before a world, setup or pitch, a new place or profession, and whenever the user is not engaged: search real material and reader discussion, keep a research note in lore. |
| `develop-element` | Working out one element (setting, a character, conflict, voice) into one committed version, at its trust level. |
| `outline` | The arc and the next scenes, checked for setbacks, cost and a late worst turn. |
| `write-scene` | Drafting prose. |
| `revise` | Changing existing prose after feedback. |

In-character input is handled in the core prompt because it can arrive at any time.

## Presets

This document describes the co-writing preset. Other kinds of story (roleplay, later storylets) are described in
`story-presets.md`. Across all of them the trust system governs the *table*: premise, cast design, tone, content
bounds and how the user and the agent work together. In roleplay it does not govern the *fiction*: what the cast does
follows from their sheets, clocks and rolls, not from putting options to the user.

## Testing

The user tests the collaboration feel by hand. Scripted evals keep the prose diagnostics and the checks for single
moments that fit, while adaptive simulated-user scenarios (`simulator` config in YAML) exercise long-horizon
continuity, epoch compaction, clock payoffs, and adversarial roleplay across 10-turn sessions.

## Open

- Whether to show trust levels and what the agent has learned about the user in the app as well as in
  `collaboration.md`.
- Model choice: Muse Spark is the default, and how well it follows this loop is untested.
- How often models call the cold reader, what it costs per story, and whether mid-story scenes should get a reading
  with a short context summary.
