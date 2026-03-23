<!-- markdownlint-disable MD033 -->
# Pre-trade Pipeline

Pit models pre-trade admission as two explicit stages plus a post-trade update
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

- Start stage: Runs fast admission checks in registration order and stops at
  the first reject
- Main stage: Runs all registered main-stage policies, aggregates rejects, and
  rolls back collected mutations when any reject is produced
- Reservation: Represents state that must be committed or rolled back
  explicitly by the caller
- Post-trade: Feeds realized outcomes back into policies through an execution
  report
- Shortcut: `execute_pre_trade` does not add a new lifecycle, it only composes
  existing `start stage` and `execute request` into one call

## Public Return Types

| Step | Rust | Python |
| --- | --- | --- |
| Start stage | `Result<Request<O>, Reject>` | `StartPreTradeResult` |
| Main stage | `Result<Reservation, Vec<Reject>>` | `ExecuteResult` |
| Post-trade | `PostTradeResult` | `PostTradeResult` |

The Rust SDK uses `Result` for business rejects. The Python SDK returns result
objects for business rejects and reserves exceptions for invalid inputs or API
misuse.

## Request

`Request` is the deferred handle returned after the `start stage` passes.

- It represents a single-use capability.
- It does not expose engine internals back to the caller.
- In Rust, `Request::execute(self)` consumes the request by type.
- In Python, calling `request.execute()` twice raises `RuntimeError`.

## Reservation

`Reservation` is the finalizable handle returned after `execute request`
passes.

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
<summary>Rust</summary>

```rust
match engine.start_pre_trade(order) {
    Ok(request) => {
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

<details>
<summary>Python</summary>

```python
start_result = engine.start_pre_trade(order=order)
if not start_result:
    reject = start_result.reject
    print(
        f"rejected by {reject.policy} "
        f"[{reject.code}]: {reject.reason}: {reject.details}"
    )
else:
    request = start_result.request
```

</details>

### Example: Execute the Main Stage and Finalize the Reservation

<details>
<summary>Rust</summary>

```rust
let request = engine.start_pre_trade(order).expect("start stage must pass");

match request.execute() {
    Ok(reservation) => reservation.commit(),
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

<details>
<summary>Python</summary>

```python
start_result = engine.start_pre_trade(order=order)
execute_result = start_result.request.execute()

if execute_result:
    execute_result.reservation.commit()
else:
    for reject in execute_result.rejects:
        print(
            f"rejected by {reject.policy} "
            f"[{reject.code}]: {reject.reason}: {reject.details}"
        )
```

</details>

### Example: Shortcut for Start + Main Stages

<details>
<summary>Rust</summary>

```rust
match engine.execute_pre_trade(order) {
    Ok(reservation) => reservation.commit(),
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

<details>
<summary>Python</summary>

```python
execute_result = engine.execute_pre_trade(order=order)
if execute_result:
    execute_result.reservation.commit()
else:
    for reject in execute_result.rejects:
        print(
            f"rejected by {reject.policy} "
            f"[{reject.code}]: {reject.reason}: {reject.details}"
        )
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
