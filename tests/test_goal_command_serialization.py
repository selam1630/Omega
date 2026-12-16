"""Structured goal commands must keep their nested S-expressions intact."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from helper import balance_parentheses


def test_update_goal_spec_keeps_goal_spec_structure():
    result = balance_parentheses(
        '(update-goal-spec (GoalSpec (intent implement) '
        '(outcome _quote_build report_quote_) (scope _quote_project A_quote_) '
        '(entities (ReportA)) (projectID ProjectA) (parentGoalID ()) '
        '(continuationOfGoalID ()) (dependencies ())))'
    )

    assert result.startswith("((update-goal-spec (GoalSpec")
    assert '(outcome "build report")' in result
    assert "(parentGoalID ())" in result


def test_new_subgoal_keeps_explicit_parent_id():
    result = balance_parentheses(
        'new-subgoal (GoalSpec (intent implement) '
        '(outcome _quote_write summary_quote_) (scope _quote_billing_quote_) '
        '(entities (Summary)) (projectID Billing) (parentGoalID GoalA) '
        '(continuationOfGoalID ()) (dependencies ()))'
    )

    assert result.startswith("((new-subgoal (GoalSpec")
    assert "(parentGoalID GoalA)" in result
