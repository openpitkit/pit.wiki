<!-- markdownlint-disable MD033 -->
# Pre-trade Pipeline

OpenPit models pre-trade admission as two explicit stages plus a post-trade update
step.

This page uses the conceptual step names `start stage`, `execute request`,
`finalize reservation`, and `apply execution report` in prose. Exact API names
stay inside the code blocks and type tables.

Non-trade operation (NTO) batch validation is handled by
`Apply account adjustments`
and documented in [Account Adjustments](Account-Adjustments).

## Lifecycle

```text
start stage
  -> start-stage policies
  -> either reject immediately or return a deferred request

execute request
  -> main-stage policies
  -> either return one or more rejects or return a reservation

finalize reservation
  -> finalize the reserved state exactly once

apply execution report
  -> update cumulative policy state from realized outcomes
```

## Stage Semantics

- Start stage: Runs fast admission checks in registration order and aggregates
  rejects from all registered policies
- Main stage: Runs all registered main-stage policies, aggregates rejects, and
  rolls back collected mutations when any reject is produced
- Reservation: Represents state that must be committed or rolled back
  explicitly by the caller
- Post-trade: Feeds realized outcomes back into policies through an execution
  report
- Shortcut: `execute pre-trade` does not add a new lifecycle, it only composes
  existing `start stage` and `execute request` into one call
- Context seam: start-stage and main-stage callbacks both receive `Pre-trade context`.
  Operation payload (`order`) stays a separate callback argument.

## Public Return Types

<!-- markdownlint-disable MD013 -->
| Step | Go | Python | Rust |
| --- | --- | --- | --- |
| Start stage | `(*pretrade.Request, []reject.Reject, error)` | `StartResult` | `Result<PreTradeRequest<_>, Reject>` |
| Main stage | `(*pretrade.Reservation, []reject.Reject, error)` | `ExecuteResult` | `Result<PreTradeReservation, Rejects>` |
| Post-trade | `PostTradeResult` | `PostTradeResult` | `PostTradeResult` |
<!-- markdownlint-enable MD013 -->

The Rust SDK uses `Result` for business rejects. The Python SDK returns result
objects for business rejects and reserves exceptions for invalid inputs or API
misuse.

## Request

`Pre-trade request` is the deferred handle returned after the `start stage` passes.

- It represents a single-use capability.
- It does not expose engine internals back to the caller.
- In Rust, `Request::execute(self)` consumes the request by type.
- In Python, calling `request.execute()` twice raises `RuntimeError`.

## Reservation

The reservation handle is returned after `execute request` passes. In Go this
is `pretrade.Reservation`; in Python this is `Reservation`; in Rust this is
`PreTradeReservation`.

- `commit` keeps the reserved state.
- `rollback` cancels it.
- Dropping a Rust reservation without finalization rolls it back
  automatically.
- In Python, finalizing the same reservation twice raises `RuntimeError`.

## Rejects

Every reject carries the same public fields across the SDKs:

| Field | Meaning |
| --- | --- |
| `policy` | Stable policy name that produced the reject |
| `code` | Stable machine-readable reject code |
| `reason` | Short human-readable reject summary |
| `details` | Case-specific explanation |
| `scope` | `order` or `account` |

`scope = account` means the caller should treat the condition as broader than
one request, for example an active kill switch.

## Execution Reports

Execution reports carry realized post-trade outcomes back into the engine.

The common record-style surface is:

- `underlying_asset` or `instrument.underlying_asset`: Asset that was traded
- `settlement_asset` or `instrument.settlement_asset`: Asset in which P&L and
  fees are measured
- `pnl`: Realized P&L contribution
- `fee`: Fee or rebate contribution

`PostTradeResult.kill_switch_triggered` is `true` when at least one registered
policy reports a blocked state after the report is applied.

### Example: Handle a Start-Stage Reject

<details>
<summary>Go</summary>

```go
request, rejects, err := engine.StartPreTrade(order)
if err != nil {
  panic(err)
}
if rejects != nil {
  for _, r := range rejects {
    fmt.Printf(
      "rejected by %s [%d]: %s (%s)\n",
      r.Policy,
      r.Code,
      r.Reason,
      r.Details,
    )
  }
  return
}
defer request.Close()
```

</details>

<details>
<summary>Python</summary>

```python
# Start stage returns either a reject or a deferred request handle.
start_result = engine.start_pre_trade(order=order)
if not start_result:
    for reject in start_result.rejects:
        print(
            f"rejected by {reject.policy} "
            f"[{reject.code}]: {reject.reason}: {reject.details}"
        )
else:
    # Keep the request object if later code wants to enter the main stage.
    request = start_result.request
```

</details>

<details>
<summary>Rust</summary>

```rust
// Start stage returns either a reject or a deferred request handle.
match engine.start_pre_trade(order) {
    Ok(request) => {
        // Keep the request object if later code wants to enter the main stage.
        let _request = request;
    }
    Err(reject) => {
        eprintln!(
            "rejected by {} [{}]: {} ({})",
            reject.policy,
            reject.code,
            reject.reason,
            reject.details
        );
    }
}
```

</details>

### Example: Execute the Main Stage and Finalize the Reservation

<details>
<summary>Go</summary>

```go
request, rejects, err := engine.StartPreTrade(order)
if err != nil {
  panic(err)
}
if rejects != nil {
  panic("start stage rejected")
}
defer request.Close()

reservation, rejects, err := request.Execute()
if err != nil {
  panic(err)
}
if rejects != nil {
  for _, r := range rejects {
    fmt.Printf(
      "rejected by %s [%d]: %s (%s)\n",
      r.Policy,
      r.Code,
      r.Reason,
      r.Details,
    )
  }
  return
}
defer reservation.Close()

// Commit only after the caller knows the reservation should become durable.
reservation.Commit()
```

</details>

<details>
<summary>Python</summary>

```python
start_result = engine.start_pre_trade(order=order)
# Main stage consumes the deferred request and returns reservation or rejects.
execute_result = start_result.request.execute()

if execute_result:
    # Commit only after the caller knows the reservation should become durable.
    execute_result.reservation.commit()
else:
    for reject in execute_result.rejects:
        print(
            f"rejected by {reject.policy} "
            f"[{reject.code}]: {reject.reason}: {reject.details}"
        )
```

</details>

<details>
<summary>Rust</summary>

```rust
let request = engine.start_pre_trade(order).expect("start stage must pass");

// Main stage consumes the deferred request and returns reservation or rejects.
match request.execute() {
    Ok(reservation) => {
        // Commit only after the caller knows the reservation should become
        // durable.
        reservation.commit()
    }
    Err(rejects) => {
        for reject in &rejects {
            eprintln!(
                "rejected by {} [{}]: {} ({})",
                reject.policy,
                reject.code,
                reject.reason,
                reject.details
            );
        }
    }
}
```

</details>

### Example: Shortcut for Start + Main Stages

<details>
<summary>Go</summary>

```go
// The shortcut runs start stage and main stage as one convenience call.
reservation, rejects, err := engine.ExecutePreTrade(order)
if err != nil {
  panic(err)
}
if rejects != nil {
  for _, r := range rejects {
    fmt.Printf(
      "rejected by %s [%d]: %s (%s)\n",
      r.Policy,
      r.Code,
      r.Reason,
      r.Details,
    )
  }
  return
}
defer reservation.Close()

// Finalization is still explicit even when the two stages are composed.
reservation.Commit()
```

</details>

<details>
<summary>Python</summary>

```python
# The shortcut runs start stage and main stage as one convenience call.
execute_result = engine.execute_pre_trade(order=order)
if execute_result:
    # Finalization is still explicit even when the two stages are composed.
    execute_result.reservation.commit()
else:
    for reject in execute_result.rejects:
        print(
            f"rejected by {reject.policy} "
            f"[{reject.code}]: {reject.reason}: {reject.details}"
        )
```

</details>

<details>
<summary>Rust</summary>

```rust
// The shortcut runs start stage and main stage as one convenience call.
match engine.execute_pre_trade(order) {
    Ok(reservation) => {
        // Finalization is still explicit even when the two stages are composed.
        reservation.commit()
    }
    Err(rejects) => {
        for reject in &rejects {
            eprintln!(
                "rejected by {} [{}]: {} ({})",
                reject.policy,
                reject.code,
                reject.reason,
                reject.details
            );
        }
    }
}
```

</details>

### Example: Apply Post-Trade Feedback

<details>
<summary>Go</summary>

```go
// Execution reports feed realized outcomes back into cumulative policy state.
result, err := engine.ApplyExecutionReport(report)
if err != nil {
  panic(err)
}
if result.KillSwitchTriggered {
  fmt.Println("halt new orders until the blocked state is cleared")
}
```

</details>

<details>
<summary>Python</summary>

```python
# Execution reports feed realized outcomes back into cumulative policy state.
result = engine.apply_execution_report(report=report)
if result.kill_switch_triggered:
    print("halt new orders until the blocked state is cleared")
```

</details>

<details>
<summary>Rust</summary>

```rust
// Execution reports feed realized outcomes back into cumulative policy state.
let result = engine.apply_execution_report(&report);
if result.kill_switch_triggered {
    eprintln!("halt new orders until the blocked state is cleared");
}
```

</details>

## Caller Responsibilities

- Finalize every successful reservation exactly once.
- Keep the reservation alive until the host system knows whether the order
  should keep consuming reserved state.
- Feed realized outcomes back through execution reports so cumulative controls
  stay aligned with external truth.

## Related Pages

- [Getting Started](Getting-Started): First end-to-end setup
- [Account Adjustments](Account-Adjustments): Non-trade (NTO) batch semantics
  and API
- [Policies](Policies): Built-in controls and custom policy hooks
- [Reject Codes](Reject-Codes): Standard business reject codes
- [Architecture](Architecture): Public integration model
