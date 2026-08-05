Feature: Paper-only copy trading for B3
  The operator can evaluate and simulate copied signals without any live broker order path.

  Background:
    Given paper-only copy trading is enabled
    And the kill switch is disabled

  Scenario: Eligible signal completes a paper lifecycle
    Given a replay-safe BUY signal with valid stop and target geometry
    And its confidence-adjusted score passes the server policy
    When the owner approves the signal
    Then exactly one order with a PAPER identifier is filled locally
    And no broker order service is called
    When the owner supplies a simulated exit price
    Then the paper position is closed with gross PnL
    And every transition is present in the audit trail

  Scenario: Duplicate source delivery is idempotent
    Given an existing signal for the owner, source and external event ID
    When the same event is delivered again
    Then the existing signal is returned
    And no second signal or paper order is created

  Scenario: Weak evidence is blocked
    Given a signal whose sample size is below the server minimum
    When the risk engine evaluates it
    Then the signal is persisted with blocked status
    And it cannot be approved

  Scenario: Kill switch blocks new exposure
    Given the owner enabled the kill switch
    When a new signal arrives or a pending signal is approved
    Then the request is locked
    But an already-open paper position can still be closed

  Scenario: Live mode cannot be enabled by configuration
    Given COPY_TRADING_PAPER_ONLY is false
    When any copy-trading operation is requested
    Then the feature fails closed
    And no live execution path becomes available
