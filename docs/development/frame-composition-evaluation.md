# Frame composition: structured goal contract and evaluation set

This is an experiment for review. It defines fields and labeled examples for
checking composition rules; it does not claim that free-text goal extraction is
solved.

## Goal fields

The `Goal` atom carries:

| Field | Meaning | Example |
| --- | --- | --- |
| `goalID` | Stable identity for a goal across turns | `GoalWeatherDaily` |
| `intent` | Controlled action type | `forecast`, `recommend`, `analyze` |
| `outcome` | Result the goal should produce | `daily forecast` |
| `scope` | Context or bounds for that result | `Addis Ababa, today` |
| `entities` | Canonical subject/entity IDs | `(CityAddis Weather)` |
| `projectID` | Optional larger task/project identity | `WeatherPlanning` |
| `parentGoalID` | Explicit parent goal for a subgoal | `GoalWeatherDaily` |
| `continuationOfGoalID` | Explicit goal continued by this request | `GoalWeatherDaily` |
| `dependencies` | Goal IDs required before this goal can finish | `(GoalCollectData)` |
| `success-criteria` | Observable completion conditions | `(ForecastAvailable)` |

The frame still carries its frame ID, parent frame ID, source, mode, and
status. Those fields constrain which candidates may be reused. Goal IDs and
dependency IDs are symbolic references; descriptions remain readable text.

## Relationship evidence and frame effects

| Relation | Evidence | Effect |
| --- | --- | --- |
| `DuplicateOf` | Intent and outcome match, with at least one explicit anchor (scope, entities, or project); any jointly supplied anchors agree; candidate is active and compatible | Reuse the active frame and record the message |
| `ContinuationOf` | `continuationOfGoalID` names the candidate goal and the candidate is active and compatible | Reuse the active frame and record the message |
| `SubgoalOf` | `parentGoalID` names an active candidate goal and the child has an intent, bounded outcome, and compatible scope/entity anchor | Create a child frame and record the parent edge |
| `DependsOn` | Query dependencies include the candidate goal or frame ID | Keep a separate frame and store the dependency relation |
| `Blocks` | Candidate dependencies include the query goal or frame ID | Keep a separate frame and store the dependency relation |
| `RelatedButSeparate` | Same explicit project ID with distinct goal specs, identical wording without enough structured evidence for reuse, or an inadmissible explicit parent | Keep separate frames and retain the relation |
| No relation | Embedding similarity or shared words alone, with no explicit relation | Create a separate frame |

The current user-message path performs deterministic local extraction without
an LLM call: it tags a small set of intents, keeps the normalized message as
the outcome, and extracts paths, URLs, explicit Frame/Goal IDs, and error codes
as entities. A matched path or URL can supply scope/project. The current
MeTTa bridge can supply the configured adapter name as fallback scope, but it
does not yet supply a concrete user or conversation ID. It never guesses
parent, continuation, or dependency IDs. Candidate embeddings are retrieval hints only: free-text
overlap cannot authorize reuse or child creation, so uncertain requests remain
separate.

For complex work, the agent can call `update-goal-spec` to add explicit local
goal details to the focused frame; that reindexes the frame and refreshes its
symbolic relations and rejects dependency updates that would introduce a cycle
in the indexed goal graph. `new-autonomous-goal` and `new-subgoal` accept structured
goal specs for goals the agent already understands. The subgoal command checks
for an active, compatible parent before creating the child. Relationship IDs
must come from inspected frame data, never a guess. These are conservative
initial rules and still need evaluation with mentor-reviewed examples before
they are treated as production routing. Per-user/channel ownership filtering
remains separate; the shared frame index does not isolate candidates by
conversation owner.

## Evaluation examples

`tests/data/frame_composition_eval.json` is a reviewable labeled set. Each row
contains an incoming goal spec, a candidate goal spec, the expected relation,
the expected frame action, and the evidence supporting that label. It covers
duplicates, continuations, child goals, explicit dependencies, same-project
independence, misleading shared words, and completed candidates.

Run the Python examples with:

```sh
pytest -q tests/test_frame_relation_symbolic.py tests/test_goal_command_serialization.py
```

The labels and action choices in this file should be reviewed with the mentor
before expanding the dataset or changing production routing defaults.
