"""Behavior checks for symbolic frame relationship classification."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def relations(monkeypatch):
    # Candidate search dependencies are not needed to exercise the rule engine.
    monkeypatch.setitem(sys.modules, "chromadb", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=object))
    monkeypatch.setitem(sys.modules, "lib_llm_ext", SimpleNamespace())
    path = Path(__file__).resolve().parents[1] / "plugins/context/frame_relation.py"
    spec = importlib.util.spec_from_file_location("frame_relation_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("query_goal", "candidate_goal", "expected"),
    [
        ("Weather forecast today", "weather forecast today", "RelatedButSeparate"),
        ("weather forecast tomorrow", "weather forecast", None),
        ("weather forecast", "weather forecast tomorrow", None),
        ("weather forecast", "weather warning", None),
        ("weather forecast", "project budget", None),
        (
            "What should I wear based on the weather?",
            "What's the weather today?",
            None,
        ),
    ],
)
def test_ambiguous_text_alone_never_mutates_frame_graph(relations, query_goal, candidate_goal, expected):
    result = relations._symbolic_relation(
        {"frameID": "Query", "parentID": "", "goal": query_goal},
        {
            "frameID": "Candidate",
            "parentID": "",
            "goal": candidate_goal,
            "status": "Active",
        },
    )

    assert (result[0] if result else None) == expected


def test_explicit_parent_ids_define_graph_relations(relations):
    subgoal = relations._symbolic_relation(
        {"frameID": "Child", "parentID": "Parent", "goal": "write report"},
        {"frameID": "Parent", "parentID": "", "goal": "research topic", "status": "Active"},
    )
    parent = relations._symbolic_relation(
        {"frameID": "Parent", "parentID": "", "goal": "research topic"},
        {"frameID": "Child", "parentID": "Parent", "goal": "write report", "status": "Active"},
    )

    assert subgoal[0] == "SubgoalOf"
    assert parent[0] == "ParentOf"


def test_explicit_goal_dependencies_define_graph_relations(relations):
    depends = relations._symbolic_relation(
        {
            "frameID": "Query",
            "parentID": "",
            "dependencies": "((FrameDependency (frameID Existing)))",
            "goal": "publish results",
        },
        {"frameID": "Existing", "parentID": "", "goal": "analyze data", "status": "Active"},
    )
    blocks = relations._symbolic_relation(
        {"frameID": "Query", "parentID": "", "goal": "analyze data"},
        {
            "frameID": "Later",
            "parentID": "",
            "dependencies": "((FrameDependency (frameID Query)))",
            "goal": "publish results",
            "status": "Active",
        },
    )

    assert depends[0] == "DependsOn"
    assert blocks[0] == "Blocks"


def test_reuse_requires_active_candidate_in_same_mode_and_source(relations):
    query = {
        "frameID": "Query", "parentID": "", "goal": "weather forecast",
        "source": "UserDirective", "mode": "Fast",
        "intent": "forecast", "outcome": "daily forecast", "scope": "Addis Ababa",
        "entities": ["AddisAbaba"], "projectID": "Weather",
    }
    candidate = {
        "frameID": "Existing", "parentID": "", "goal": "weather forecast",
        "source": "UserDirective", "mode": "Fast", "status": "Active",
        "intent": "forecast", "outcome": "daily forecast", "scope": "Addis Ababa",
        "entities": ["AddisAbaba"], "projectID": "Weather",
    }
    assert relations._symbolic_relation(query, candidate)[0] == "DuplicateOf"

    for field, value in (("mode", "Slow"), ("source", "AgentDirective")):
        incompatible = {**candidate, field: value}
        assert relations._symbolic_relation(query, incompatible)[0] == "RelatedButSeparate"
    completed = {**candidate, "status": "Completed"}
    assert relations._symbolic_relation(query, completed)[0] == "FollowUp"


def test_labeled_goal_spec_evaluation_set(relations):
    dataset = Path(__file__).parent / "data/frame_composition_eval.json"
    cases = json.loads(dataset.read_text(encoding="utf-8"))
    action_by_relation = {
        "DuplicateOf": "ReuseExistingFrame",
        "ContinuationOf": "ReuseExistingFrame",
        "SubgoalOf": "CreateChildFrame",
        "ParentOf": "CreateSeparateFrame",
        "DependsOn": "CreateSeparateFrame",
        "Blocks": "CreateSeparateFrame",
        "FollowUp": "CreateSeparateFrame",
        "RelatedButSeparate": "CreateSeparateFrame",
        None: "CreateSeparateFrame",
    }

    for case in cases:
        relation = relations._symbolic_relation(case["query"], case["candidate"])
        predicted = relation[0] if relation else None
        assert predicted == case["relation"], case["id"]
        assert action_by_relation.get(predicted, "CreateSeparateFrame") == case["action"], case["id"]


def test_goal_atoms_are_joined_to_frame_sketches(relations):
    frames = relations._parse_frame_sketches(
        '(Frame (frameID F1) (parent-frameID ()) (status Active) '
        '(source UserDirective) (frame-mode Fast) (deliverables ("forecast"))) '
        '(Goal (goalID G1) (frameID F1) (intent forecast) '
        '(outcome "daily forecast") (scope "Addis Ababa") '
        '(entities (Addis-Ababa)) (projectID WeatherProject) '
        '(parentGoalID ()) (continuationOfGoalID ()) (dependencies ()) '
        '(ownerID "telegram:owner-a"))'
    )

    assert frames[0]["goalID"] == "G1"
    assert frames[0]["intent"] == "forecast"
    assert frames[0]["outcome"] == "daily forecast"
    assert frames[0]["scope"] == "Addis Ababa"
    assert frames[0]["projectID"] == "WeatherProject"
    assert frames[0]["ownerID"] == "telegram:owner-a"


@pytest.mark.parametrize(
    ("message", "expected_intent", "expected_scope", "expected_project"),
    [
        ("Fix the error in ./src/frame.py", "debug", "./src", "src"),
        ("Implement a report for https://example.org/docs/page", "implement", "example.org", "example.org"),
        ("Fix /var/log/app.log", "debug", "/var", "var"),
        ("What is a frame?", "question", "", ""),
        ("Continue", "Unspecified", "", ""),
    ],
)
def test_deterministic_local_goal_extraction(relations, message, expected_intent, expected_scope, expected_project):
    result = relations._extract_goal_baseline(message)
    assert result["intent"] == expected_intent
    assert result["scope"] == expected_scope
    assert result["projectID"] == expected_project
    assert result["outcome"] == message
    assert result["parentGoalID"] == ""
    assert result["continuationOfGoalID"] == ""
    assert result["dependencies"] == []


def test_message_local_entities_capture_paths_urls_and_explicit_ids(relations):
    spec = relations._extract_goal_baseline(
        "Debug Frame-Weather at https://example.org/api and /var/log/app.log, code E123"
    )
    assert "Frame-Weather" in spec["entities"]
    assert "https://example.org/api" in spec["entities"]
    assert "/var/log/app.log" in spec["entities"]
    assert "E123" in spec["entities"]


def test_structured_goal_update_validation(relations):
    valid = relations.cfv2_update_goal_spec(
        "FrameA",
        '(GoalSpec (intent implement) (outcome "build report") (scope "project A") '
        '(entities (ReportA)) (projectID ProjectA) (parentGoalID ()) '
        '(continuationOfGoalID ()) (dependencies ()))',
    )
    assert valid.startswith("(GoalSpec ")
    assert "(outcome \"build report\")" in valid
    assert relations.cfv2_update_goal_spec("FrameA", "(GoalSpec (intent Unspecified))").startswith(
        "(GoalSpecUpdate InvalidIntent"
    )
    for relationship_field, value in (
        ("parentGoalID", "GoalParent"),
        ("continuationOfGoalID", "GoalParent"),
        ("dependencies", "(GoalParent)"),
    ):
        relationship_update = valid.replace(
            f"({relationship_field} ())", f"({relationship_field} {value})"
        )
        assert relations.cfv2_update_goal_spec("FrameA", relationship_update).startswith(
            "(GoalSpecUpdate RelationalFieldsAreComposerOwned"
        )


def test_structured_goal_commands_require_fields_and_subgoal_parent(relations):
    valid_goal = (
        '(GoalSpec (intent implement) (outcome "build report") (scope "project A") '
        '(entities (ReportA)) (projectID ProjectA) (parentGoalID ()) '
        '(continuationOfGoalID ()) (dependencies ()))'
    )
    assert relations.cfv2_validate_goal_spec(valid_goal).startswith("(GoalSpec ")
    assert relations.cfv2_validate_subgoal_spec(valid_goal).startswith(
        "(GoalSpecUpdate MissingParentGoalID"
    )
    child_goal = valid_goal.replace("(parentGoalID ())", "(parentGoalID GoalA)")
    assert relations.cfv2_validate_subgoal_spec(child_goal).startswith("(GoalSpec ")


def test_explicit_parent_goal_requires_compatible_structured_scope(relations):
    query = {
        "frameID": "Child", "parentGoalID": "GoalParent", "intent": "implement",
        "outcome": "write summary", "scope": "billing service", "entities": ["summary"],
        "projectID": "billing",
    }
    candidate = {
        "frameID": "Parent", "goalID": "GoalParent", "status": "Active",
        "scope": "weather dashboard", "entities": ["forecast"], "projectID": "weather",
    }
    assert relations._symbolic_relation(query, candidate)[0] == "RelatedButSeparate"


def test_channel_is_only_a_fallback_scope_not_a_relation_id(relations):
    spec = relations._extract_goal_baseline("Explain the frame", channel="telegram")
    assert spec["scope"] == "telegram"
    assert spec["parentGoalID"] == ""
    assert spec["continuationOfGoalID"] == ""


def test_composition_default_candidate_shortlist_is_twenty(relations):
    assert relations.cfv2_compose_frame_relations.__defaults__[-1] == 20


def test_explicit_goal_lookup_does_not_depend_on_embedding_rank(relations, monkeypatch):
    class Collection:
        def get(self, *, where=None, ids=None, include=None):
            assert where == {"goalID": "GoalParent"}
            return {
                "ids": ["ParentFrame"],
                "documents": ["(Frame (frameID ParentFrame) (deliverable parent goal))"],
                "metadatas": [{"goalID": "GoalParent", "status": "Active", "ownerID": "telegram:owner-a"}],
            }

    monkeypatch.setattr(relations, "_get_collection", lambda provider: Collection())
    hits = relations._search_explicit_goal_targets(
        {"frameID": "ChildFrame", "parentGoalID": "GoalParent", "ownerID": "telegram:owner-a"}, "Local"
    )
    assert [hit["frameID"] for hit in hits] == ["ParentFrame"]


def test_frame_candidates_are_scoped_to_matching_owner(relations, monkeypatch):
    class Collection:
        def count(self):
            return 2

        def query(self, **kwargs):
            assert kwargs["where"] == {"ownerID": "telegram:owner-a"}
            return {
                "ids": [["SameWordsOtherOwner", "SameOwner"]],
                "documents": [["other", "mine"]],
                "metadatas": [[
                    {"ownerID": "telegram:owner-b"},
                    {"ownerID": "telegram:owner-a"},
                ]],
                "distances": [[0.01, 0.2]],
            }

    monkeypatch.setattr(relations, "_get_collection", lambda _provider: Collection())
    hits = relations._search_top_k(
        {"frameID": "Query", "ownerID": "telegram:owner-a"}, [0.1], "Local", 20
    )
    assert [hit["frameID"] for hit in hits] == ["SameOwner"]


def test_unscoped_query_does_not_retrieve_shared_candidates(relations, monkeypatch):
    monkeypatch.setattr(relations, "_get_collection", lambda *_: pytest.fail("must fail closed"))
    assert relations._search_top_k({"frameID": "Query"}, [0.1], "Local", 20) == []


def test_dependency_updates_reject_cycles(relations, monkeypatch):
    class Collection:
        def get(self, *, include=None):
            return {
                "ids": ["FrameA", "FrameB"],
                "metadatas": [
                    {"goalID": "GoalA", "dependencies": "()"},
                    {"goalID": "GoalB", "dependencies": "(GoalA)"},
                ],
            }

    monkeypatch.setattr(relations, "_get_collection", lambda provider: Collection())
    assert relations._goal_dependency_cycle("FrameA", ["GoalB"], "Local") is True
    assert relations._goal_dependency_cycle("FrameA", ["GoalC"], "Local") is False


def test_completed_goal_becomes_follow_up_not_reuse(relations):
    result = relations._symbolic_relation(
        {"frameID": "New", "goalID": "GoalA", "goal": "same goal", "source": "UserDirective", "mode": "Fast"},
        {"frameID": "Old", "goalID": "GoalA", "goal": "same goal", "status": "Completed", "source": "UserDirective", "mode": "Fast"},
    )
    assert result[0] == "FollowUp"


def test_classifier_returns_existing_relation_atom_fields(relations):
    output = relations._classify_relations(
        {
            "frameID": "Query",
            "parentID": "UNKNOWN",
            "goal": "weather forecast tomorrow",
            "deliverable": "weather forecast tomorrow",
        },
        [
            {
                "frameID": "Candidate",
                "document": "(Frame (frameID Candidate) (parentID ()) (status Active) "
                "(deliverable weather forecast) (results ()))",
                "metadata": {"parentID": "", "status": "Active"},
                "distance": 0.1,
            }
        ],
        ["SubgoalOf", "Unrelated"],
    )

    assert output == []


def test_classifier_omits_relations_not_supported_by_rules(relations):
    output = relations._classify_relations(
        {"frameID": "Query", "parentID": "UNKNOWN", "goal": "weather forecast"},
        [
            {
                "frameID": "Candidate",
                "document": "(Frame (frameID Candidate) (parentID ()) (status Active) "
                "(deliverable project budget) (results ()))",
                "metadata": {"parentID": "", "status": "Active"},
                "distance": 0.1,
            }
        ],
        ["RelatedButSeparate", "Unrelated"],
    )

    assert output == []


def test_composition_search_does_not_index_a_speculative_frame(relations, monkeypatch):
    monkeypatch.setattr(relations, "_embed_texts", lambda texts, provider: [[0.1, 0.2]])
    monkeypatch.setattr(relations, "_search_top_k", lambda *args: [])

    def unexpected_index(*args, **kwargs):
        raise AssertionError("composition indexed a frame before its action was chosen")

    monkeypatch.setattr(relations, "_upsert_changed_frames", unexpected_index)
    result = relations.cfv2_compose_frame_relations(
        '(Frame (frameID Query) (parent-frameID ()) (source UserDirective) '
        '(status Active) (frame-mode Fast) (goal "check weather") '
        '(deliverables ("check weather")) (results ()))',
        "Query",
        "(DuplicateOf ContinuationOf SubgoalOf RelatedButSeparate Unrelated)",
        "Local",
        5,
    )

    assert result == "()"


def test_explicit_relation_resolution_skips_embedding_search(relations, monkeypatch):
    monkeypatch.setattr(
        relations,
        "_parse_frame_sketches",
        lambda _repr: [{
            "frameID": "Child", "parentID": "", "status": "Active", "priority": 1.0,
            "goal": "write report", "deliverable": "write report", "results": "",
            "source": "UserDirective", "mode": "Fast", "dependencies": "()",
            "goalID": "", "intent": "implement", "outcome": "write report",
            "scope": "reporting", "entities": "(Report)", "projectID": "Reports",
            "parentGoalID": "GoalParent", "continuationOfGoalID": "",
        }],
    )
    monkeypatch.setattr(relations, "_search_explicit_goal_targets", lambda *_: [{
        "frameID": "Parent", "document": "(Frame (frameID Parent) (deliverable reports))",
        "metadata": {
            "goalID": "GoalParent", "status": "Active", "scope": "reporting",
            "entities": "(Report)", "projectID": "Reports", "source": "UserDirective", "mode": "Fast",
        }, "distance": 0.0,
    }])
    monkeypatch.setattr(relations, "_embed_texts", lambda *_: (_ for _ in ()).throw(
        AssertionError("explicit IDs should bypass embedding search")))
    result = relations.cfv2_compose_frame_relations(
        "ignored", "Child", "(SubgoalOf RelatedButSeparate)", "Local", 5)
    assert "SubgoalOf" in result


def test_admitted_frame_can_be_indexed_separately(relations, monkeypatch):
    indexed = []
    monkeypatch.setattr(relations, "_upsert_changed_frames", lambda frames, provider: indexed.append((frames, provider)))

    result = relations.cfv2_index_frame(
        '(Frame (frameID Admitted) (parent-frameID Parent) (source UserDirective) '
        '(status Active) (frame-mode Fast) (deliverables ("weather forecast")) '
        '(results ())) (Goal (frameID Admitted) (ownerID "telegram:owner-a"))',
        "Local",
    )

    assert result == "FRAME-INDEXED"
    assert indexed[0][0][0]["frameID"] == "Admitted"
    assert indexed[0][0][0]["parentID"] == "Parent"
    assert indexed[0][1] == "Local"
