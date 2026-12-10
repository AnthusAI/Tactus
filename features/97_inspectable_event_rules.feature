Feature: Inspectable event rules
  As a procedure author and host integrator
  I want On.event conditions built from matcher helpers to be printable, explainable and testable
  So that I can see why an event matched without running a handler, and plain functions stay pure

  Scenario: tactus inbox show prints matcher trees and flags custom escape-hatch functions
    Given an inspectable desk file with a matcher rule and a plain function rule
    When I run tactus inbox show on the inspectable desk file
    Then the matcher rule prints as a human-readable condition tree
    And the plain function rule is marked as an uninspectable custom function

  Scenario: Dry-run reports matched rules and true leaves without running handlers
    Given an inspectable desk file with side-effecting handlers
    When the sample event "urgent payment from outside" is evaluated with tactus inbox test
    Then the report says which rules matched and which leaf conditions were true
    And no handler of the inspectable desk ran

  Scenario: Built-in Specifications steps assert a rule matches or misses a sample event
    Given an inspectable desk file with a matcher rule and a plain function rule
    Then the built-in step for a matching sample event passes for the matcher rule
    And the built-in step for a missing sample event passes for the matcher rule

  Scenario: Raw Lua comparisons inside matcher combinators fail closed at load time
    Given an inspectable desk file whose rule passes an eager Lua comparison into all_of
    When the inspectable desk file is validated
    Then validation fails with advice to use equals or a when function

  Scenario: Plain-function conditions cannot call side-effecting primitives or hang the loop
    Given an inspectable desk file whose conditions call a tool, Outbox.send and loop forever
    When an event is sent into the running inspectable desk
    Then the failing conditions are treated as non-matching
    And the healthy rule after them still ran
