!(import! &self ./tests/lib/utils)
!(import! &self ../src/helper.py)
!(import! &self ../plugins/context/frame_helpers.py)
!(import! &self ../src/providers.py)
!(import! &self ../src/utils)
!(assertaPredicate (Predicate (library_path (projectRootDirectory))))
!(import! &self ../src/logger.py)
!(import! &self ../src/log)
!(import! &self ../src/skills)
!(import! &self ../plugins/context/contextframe)
!(import! &self ../plugins/context/contextframeskill)
!(import! &self ../src/context_provider)
!(import! &self ../src/loop)

;; Relation labels have deterministic effects in the frame algebra.
!(test
   (==
      (cfv2-relation-class
         (Relation (FrameID-1 New) (FrameID-2 Existing)
                   (Class DuplicateOf) (Reason "same goal") (Confidence 1.0)))
      DuplicateOf)
   True)
!(test
   (==
      (cfv2-compose-action
         ((Relation (FrameID-1 New) (FrameID-2 Existing)
                    (Class DuplicateOf) (Reason "same goal") (Confidence 1.0))))
      (CompositionAction ReuseExistingFrame Existing DuplicateOf))
   True)
!(test
   (==
      (cfv2-compose-action
         ((Relation (FrameID-1 New) (FrameID-2 Existing)
                    (Class ContinuationOf) (Reason "same active goal") (Confidence 1.0))))
      (CompositionAction ReuseExistingFrame Existing ContinuationOf))
   True)
!(test
   (==
      (cfv2-compose-action
         ((Relation (FrameID-1 New) (FrameID-2 Parent)
                    (Class SubgoalOf) (Reason "child goal") (Confidence 1.0))))
      (CompositionAction CreateChildFrame Parent SubgoalOf))
   True)
!(test
   (==
      (cfv2-compose-action
         ((Relation (FrameID-1 New) (FrameID-2 Related)
                    (Class RelatedButSeparate) (Reason "related topic") (Confidence 1.0))))
      (CompositionAction CreateSeparateFrame Related RelatedButSeparate))
   True)
!(test
   (== (cfv2-compose-action ())
       (CompositionAction CreateSeparateFrame () Unrelated))
   True)

;; Build one active frame and a namespace for its children.
(= (test-composition-frame $frameID $subFrameSpace)
   (Frame
      (frameID $frameID)
      (parent-frameID ())
      (source UserDirective)
      (priority 1.0)
      (goal-namespace ())
      (status Active)
      (frame-mode Fast)
      (hypotheses ())
      (method ())
      (history-summary "")
      (modules ())
      (budget ())
      (constraints ())
      (deliverables ())
      (sub-frame-namespace $subFrameSpace)
      (results ())
      (created-at ())
      (updated-at ())
      (completed-timestamp ())
      (completed-summary ())))

!(cfv2-init-context-frames)
!(change-state! &test-parent-subspace ())
!(change-state! &cfv2-active-framespace
   ((test-composition-frame ExistingFrame &test-parent-subspace)))
!(let $goal (cfv2-make-goal GoalSchemaTest ExistingFrame ChildSchemaTest ()
      "daily forecast" UserDirective 1.0 (ForecastAvailable))
   (test (contains-text (repr $goal) "intent") True))
!(let $goal (cfv2-make-goal GoalSchemaTest ExistingFrame ChildSchemaTest ()
      "daily forecast" UserDirective 1.0 (ForecastAvailable))
   (test (contains-text (repr $goal) "outcome") True))
!(let $goal (cfv2-make-goal GoalSchemaTest ExistingFrame ChildSchemaTest ()
      "daily forecast" UserDirective 1.0 (ForecastAvailable))
   (test (contains-text (repr $goal) "scope") True))
!(let $goal (cfv2-make-goal GoalSchemaTest ExistingFrame ChildSchemaTest ()
      "daily forecast" UserDirective 1.0 (ForecastAvailable))
   (test (contains-text (repr $goal) "entities") True))
!(let $goal (cfv2-make-goal GoalSchemaTest ExistingFrame ChildSchemaTest ()
      "daily forecast" UserDirective 1.0 (ForecastAvailable))
   (test (contains-text (repr $goal) "projectID") True))
!(let $goal (cfv2-make-goal GoalSchemaTest ExistingFrame ChildSchemaTest ()
      "daily forecast" UserDirective 1.0 (ForecastAvailable))
   (test (contains-text (repr $goal) "dependencies") True))
!(let $goal (cfv2-make-goal GoalSchemaTest ExistingFrame ChildSchemaTest ()
      "daily forecast" UserDirective 1.0 (ForecastAvailable))
   (test (contains-text (repr $goal) "success-criteria") True))
!(let $goal (cfv2-make-goal GoalSchemaTest ExistingFrame ChildSchemaTest ()
      "daily forecast" UserDirective 1.0 (ForecastAvailable))
   (test (contains-text (repr $goal) "ownerID") True))

;; A continuation focuses and updates the existing frame's history.
!(test
   (==
      (cfv2-compose-reuse-target
         ((Relation (FrameID-1 IncomingFrame) (FrameID-2 ExistingFrame)
                    (Class ContinuationOf) (Reason "same active goal") (Confidence 1.0))))
      ExistingFrame)
   True)
!(cfv2-route-user-message-to-frame ExistingFrame "Add the forecast for tomorrow" Fast)
!(test (== (get-state &cfv2-current-frame-id) ExistingFrame) True)
!(test
   (not (== () (cfv2-get-frame-events ExistingFrame Directive)))
   True)

;; A subgoal stays separate and is registered in the selected parent's space.
!(test
   (==
      (cfv2-compose-child-parent
         ((Relation (FrameID-1 IncomingChild) (FrameID-2 ExistingFrame)
                    (Class SubgoalOf) (Reason "child goal") (Confidence 1.0))))
      ExistingFrame)
   True)
!(cfv2-register-child-subframe
   ExistingFrame
   (SubFrame (sub-frameID ChildSubFrame) (frameID ChildFrame)
      (priority 1.0) (status Active) (goal ()) (deliverables ())
      (dependencies ()) (created-at ()) (completed-at ())
      (completion-summary ())))
!(test (contains-text (repr (get-state &test-parent-subspace)) "ChildFrame") True)
