<!-- markdownlint-disable MD033 -->
# Pre-trade Pipeline

OpenPit models pre-trade admission as two explicit stages plus a post-trade
update step. Prose uses the conceptual step names `start stage`, `execute
request`, `finalize reservation`, and `apply execution report`; exact API
names stay inside the code blocks and type tables.

Non-trade operation (NTO) batch validation is handled by `apply account
adjustments` and documented in [Account Adjustments](Account-Adjustments).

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

- Start stage: runs fast admission checks in registration order and
  aggregates rejects from all registered policies.
- Main stage: runs all registered main-stage policies, aggregates rejects,
  and rolls back collected mutations when any reject is produced.
- Reservation: state that must be committed or rolled back explicitly by the
  caller.
- Post-trade: feeds realized outcomes back into policies through an
  execution report.
- Shortcut: `execute pre-trade` composes `start stage` and `execute request`
  into one call; it does not introduce a new lifecycle.
- Context seam: start-stage and main-stage callbacks both receive
  `Pre-trade context`. Operation payload (`order`) stays a separate callback
  argument.

### Drop Copy

Drop copy is a separate admission operation for a new order. It accepts only
orders with an explicit limit price. A completed market order is invalid input
because the engine cannot determine its execution price after the fact; it
fails before any policy is evaluated. Drop copy runs the same start-stage and
main-stage policies in registration order and keeps every normal policy
effect: state changes, mutations, locks, account adjustments, outcomes, and
account blocks. Existing account and account-group blocks and policy rejects
are ignored only when deciding whether the current order may proceed, so it
still returns a normal reservation with the usual commit or rollback
lifecycle. An account-scoped violation is still recorded by the policy and
engine with its normal reason, and processing continues through the remaining
policies; the resulting block affects later ordinary orders.
Execution reports are not a drop-copy operation and keep their ordinary
behavior.

## Public Return Types

<!-- markdownlint-disable MD013 -->
| Step | Go | Python | JS | C++ | Rust |
| --- | --- | --- | --- | --- | --- |
| Start stage | `(*pretrade.Request, []reject.Reject, error)` | `StartResult` | `StartResult` | `pretrade::StartResult` | `Result<PreTradeRequest<_>, Rejects>` |
| Main stage | `(*pretrade.Reservation, []reject.Reject, error)` | `ExecuteResult` | `ExecuteResult` | `pretrade::ExecuteResult` | `Result<PreTradeReservation, Rejects>` |
| Drop copy | `(*pretrade.Reservation, error)` | `Reservation` | `Reservation` | `pretrade::Reservation` | `Result<PreTradeReservation, RequestFieldAccessError>` |
| Post-trade | `PostTradeResult` | `PostTradeResult` | `PostTradeResult` | `PostTradeResult` | `PostTradeResult` |
<!-- markdownlint-enable MD013 -->

The Rust SDK uses `Result` for business rejects. The Python SDK returns result
objects for business rejects and reserves exceptions for invalid inputs or API
misuse.

## Request

`Pre-trade request` is the deferred, single-use handle returned after the
`start stage` passes. The main stage consumes it.

- In Rust, `Request::execute(self)` consumes the request by type.
- In Python, calling `request.execute()` twice raises `RuntimeError`.

## Reservation

The reservation handle is returned after `execute request` passes (see the
return-type table above for the per-language name).

- `commit` keeps the reserved state.
- `rollback` cancels it.
- Dropping a Rust reservation without finalization rolls it back
  automatically.
- Destroying an unresolved C++ reservation rolls it back automatically. Call
  `Commit()` or `Rollback()` explicitly when the decision is known; RAII is the
  exception-safety fallback.
- In Python, finalizing the same reservation twice raises `RuntimeError`.

The reservation also carries a [pre-trade lock](Pre-Trade-Lock): the
reservation-time context a policy needs to reconcile later. If a registered
policy (such as [Spot Funds](Spot-Funds)) reconciles fills against what it
reserved, read the lock off the reservation, persist it, and attach it to every
execution report for that order - see [Execution Reports](#execution-reports).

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

- `underlying asset` or `instrument`.`underlying asset`: asset that was traded
- `settlement asset` or `instrument`.`settlement asset`: asset in which P&L and
  fees are measured
- `pnl`: realized P&L contribution
- `fee`: fee or rebate contribution
- `lock`: the [pre-trade lock](Pre-Trade-Lock) captured at reservation time;
  attach the order's stored lock so reconciling policies can settle the
  reservation. Omitting it can block the account with `MissingRequiredField`.

`PostTradeResult` `account blocks` is non-empty when at least one registered
policy reports a blocked state after the report is applied. Post-trade
processing is not atomic: account-PnL and account-adjustment outcomes describe
mutations that are already applied. Consume and propagate both outcome lists
even when account blocks are present.

### Example: Handle a Start-Stage Reject

<details>
<summary>Go</summary>

<!-- Test mirror: pit/bindings/go/examples_wiki_test.go -->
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

<!-- Test mirror: pit/bindings/python/tests/integration/test_examples_wiki.py -->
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
<summary>JavaScript</summary>

<!-- Test mirror: pit/bindings/js/tests/examples_wiki.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { TradeAmount } from "@openpit/engine/param";
import { type OrderInit } from "@openpit/engine/model";
import { buildOrderValidation } from "@openpit/engine/pretrade/policies";

const engine = Engine.builder().builtin(buildOrderValidation()).build();
const order: OrderInit = {
  operation: {
    underlyingAsset: "AAPL",
    settlementAsset: "USD",
    accountId: 99224416,
    side: "BUY",
    tradeAmount: TradeAmount.quantity("100"),
    price: "185",
  },
};

// Start stage returns either rejects or a deferred request handle.
const start = engine.startPreTrade(order);
if (!start.ok) {
  for (const reject of start.rejects) {
    console.log(
      `rejected by ${reject.policy} [${reject.code}]: ${reject.reason}: ${reject.details}`,
    );
  }
} else {
  // Keep the request object if later code wants to enter the main stage.
  const request = start.request;
  if (request === undefined) {
    throw new Error("accepted start result is missing its request");
  }
  void request;
}
```

</details>

<details>
<summary>C++</summary>

<!-- Test mirror: pit/bindings/cpp/test/wiki/pre_trade_pipeline_test.cpp -->
```cpp
// Start stage returns either a reject or a deferred request handle.
openpit::pretrade::StartResult startResult = engine.StartPreTrade(order);
if (!startResult.Passed()) {
  for (const openpit::pretrade::Reject& reject : startResult.rejects) {
    std::cout << "rejected by " << reject.policy << " ["
              << static_cast<int>(reject.code) << "]: " << reject.reason
              << ": " << reject.details << '\n';
  }
} else {
  // Keep the request if later code wants to enter the main stage.
  openpit::pretrade::Request request = std::move(*startResult.request);
}
```

</details>

<details>
<summary>Rust</summary>

<!-- Test mirror: pit/crates/openpit/tests/examples_wiki.rs -->
```rust
// Start stage returns either a reject or a deferred request handle.
match engine.start_pre_trade(order) {
    Ok(request) => {
        // Keep the request object if later code wants to enter the main stage.
        let _request = request;
    }
    Err(rejects) => {
        for reject in rejects.iter() {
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

### Example: Execute the Main Stage and Finalize the Reservation

<details>
<summary>Go</summary>

<!-- Test mirror: pit/bindings/go/examples_wiki_test.go -->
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

<!-- Test mirror: pit/bindings/python/tests/integration/test_examples_wiki.py -->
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
<summary>JavaScript</summary>

<!-- Test mirror: pit/bindings/js/tests/examples_wiki.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { TradeAmount } from "@openpit/engine/param";
import { type OrderInit } from "@openpit/engine/model";
import { buildOrderValidation } from "@openpit/engine/pretrade/policies";

const engine = Engine.builder().builtin(buildOrderValidation()).build();
const order: OrderInit = {
  operation: {
    underlyingAsset: "AAPL",
    settlementAsset: "USD",
    accountId: 99224416,
    side: "BUY",
    tradeAmount: TradeAmount.quantity("100"),
    price: "185",
  },
};
const start = engine.startPreTrade(order);
const request = start.request;
if (request === undefined) {
  throw new Error("start stage must accept the order");
}

// Main stage consumes the deferred request and returns a reservation or
// rejects.
const execute = request.execute();

if (execute.ok) {
  // Commit only after the caller knows the reservation should become durable.
  const reservation = execute.reservation;
  if (reservation === undefined) {
    throw new Error("accepted execute result is missing its reservation");
  }
  reservation.commit();
} else {
  for (const reject of execute.rejects) {
    console.log(
      `rejected by ${reject.policy} [${reject.code}]: ${reject.reason}: ${reject.details}`,
    );
  }
}
```

</details>

<details>
<summary>C++</summary>

<!-- Test mirror: pit/bindings/cpp/test/wiki/pre_trade_pipeline_test.cpp -->
```cpp
openpit::pretrade::StartResult startResult = engine.StartPreTrade(order);
// Main stage consumes the deferred request and returns reservation or rejects.
openpit::pretrade::ExecuteResult executeResult = startResult.request->Execute();

if (executeResult.Passed()) {
  // Commit only after the caller knows the reservation should become durable.
  executeResult.reservation->Commit();
} else {
  for (const openpit::pretrade::Reject& reject : executeResult.rejects) {
    std::cout << "rejected by " << reject.policy << " ["
              << static_cast<int>(reject.code) << "]: " << reject.reason
              << ": " << reject.details << '\n';
  }
}
```

</details>

<details>
<summary>Rust</summary>

<!-- Test mirror: pit/crates/openpit/tests/examples_wiki.rs -->
```rust
let request = engine.start_pre_trade(order).expect("start stage must pass");

// Main stage consumes the deferred request and returns reservation or rejects.
match request.execute() {
    Ok(mut reservation) => {
        // Commit only after the caller knows the reservation should become durable.
        reservation.commit()
    }
    Err(rejects) => {
        for reject in rejects.iter() {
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

<!-- Test mirror: pit/bindings/go/examples_wiki_test.go -->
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

<!-- Test mirror: pit/bindings/python/tests/integration/test_examples_wiki.py -->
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
<summary>JavaScript</summary>

<!-- Test mirror: pit/bindings/js/tests/examples_wiki.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { TradeAmount } from "@openpit/engine/param";
import { type OrderInit } from "@openpit/engine/model";
import { buildOrderValidation } from "@openpit/engine/pretrade/policies";

const engine = Engine.builder().builtin(buildOrderValidation()).build();
const order: OrderInit = {
  operation: {
    underlyingAsset: "AAPL",
    settlementAsset: "USD",
    accountId: 99224416,
    side: "BUY",
    tradeAmount: TradeAmount.quantity("100"),
    price: "185",
  },
};

// The shortcut runs start stage and main stage as one convenience call.
const execute = engine.executePreTrade(order);
if (execute.ok) {
  // Finalization is still explicit even when the two stages are composed.
  const reservation = execute.reservation;
  if (reservation === undefined) {
    throw new Error("accepted execute result is missing its reservation");
  }
  reservation.commit();
} else {
  for (const reject of execute.rejects) {
    console.log(
      `rejected by ${reject.policy} [${reject.code}]: ${reject.reason}: ${reject.details}`,
    );
  }
}
```

</details>

<details>
<summary>C++</summary>

<!-- Test mirror: pit/bindings/cpp/test/wiki/pre_trade_pipeline_test.cpp -->
```cpp
// The shortcut runs start stage and main stage as one convenience call.
openpit::pretrade::ExecuteResult executeResult = engine.ExecutePreTrade(order);
if (executeResult.Passed()) {
  // Finalization is still explicit even when the two stages are composed.
  executeResult.reservation->Commit();
} else {
  for (const openpit::pretrade::Reject& reject : executeResult.rejects) {
    std::cout << "rejected by " << reject.policy << " ["
              << static_cast<int>(reject.code) << "]: " << reject.reason
              << ": " << reject.details << '\n';
  }
}
```

</details>

<details>
<summary>Rust</summary>

<!-- Test mirror: pit/crates/openpit/tests/examples_wiki.rs -->
```rust
// The shortcut runs start stage and main stage as one convenience call.
match engine.execute_pre_trade(order) {
    Ok(mut reservation) => {
        // Finalization is still explicit even when the two stages are composed.
        reservation.commit()
    }
    Err(rejects) => {
        for reject in rejects.iter() {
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

<!-- Test mirror: pit/bindings/go/examples_wiki_test.go -->
```go
// Execution reports feed realized outcomes back into cumulative policy state.
result, err := engine.ApplyExecutionReport(report)
if err != nil {
  panic(err)
}
for _, outcome := range result.AccountPnls {
  fmt.Printf("account P&L outcome for %v\n", outcome.AccountID)
}
for _, outcome := range result.AccountAdjustments {
  fmt.Printf("account adjustment from group %d\n", outcome.PolicyGroupID)
}
if len(result.AccountBlocks) > 0 {
  fmt.Println("halt new orders until the blocked state is cleared")
}
```

</details>

<details>
<summary>Python</summary>

<!-- Test mirror: pit/bindings/python/tests/integration/test_examples_wiki.py -->
```python
# Execution reports feed realized outcomes back into cumulative policy state.
result = engine.apply_execution_report(report=report)
for outcome in result.account_pnls:
    print(f"account P&L outcome for {outcome.account_id}")
for outcome in result.account_adjustments:
    print(f"account adjustment from group {outcome.policy_group_id}")
if result.account_blocks:
    print("halt new orders until the blocked state is cleared")
```

</details>

<details>
<summary>JavaScript</summary>

<!-- Test mirror: pit/bindings/js/tests/examples_wiki.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { type ExecutionReportInit } from "@openpit/engine/model";
import { buildOrderValidation } from "@openpit/engine/pretrade/policies";

const engine = Engine.builder().builtin(buildOrderValidation()).build();
const report: ExecutionReportInit = {
  operation: {
    underlyingAsset: "AAPL",
    settlementAsset: "USD",
    accountId: 99224416,
    side: "BUY",
  },
  financialImpact: { pnl: "-50", fee: "3.4" },
};

// Execution reports feed realized outcomes back into cumulative policy state.
const result = engine.applyExecutionReport(report);
for (const outcome of result.accountPnls) {
  console.log(`account P&L outcome for ${outcome.accountId.toString()}`);
}
for (const outcome of result.accountAdjustments) {
  console.log(`account adjustment from group ${outcome.policyGroupId}`);
}
if (result.accountBlocks.length > 0) {
  console.log("halt new orders until the blocked state is cleared");
}
```

</details>

<details>
<summary>C++</summary>

<!-- Test mirror: pit/bindings/cpp/test/wiki/pre_trade_pipeline_test.cpp -->
```cpp
// Execution reports feed realized outcomes back into cumulative policy state.
const openpit::PostTradeResult result = engine.ApplyExecutionReport(report);
for (const auto& outcome : result.accountPnls) {
  std::cout << "account P&L outcome for " << outcome.accountId.ToString()
            << '\n';
}
for (const auto& outcome : result.accountAdjustments) {
  std::cout << "account adjustment from group "
            << outcome.policyGroupId.Value() << '\n';
}
if (!result.accountBlocks.empty()) {
  std::cout << "halt new orders until the blocked state is cleared" << '\n';
}
```

</details>

<details>
<summary>Rust</summary>

<!-- Test mirror: pit/crates/openpit/tests/examples_wiki.rs -->
```rust
// Execution reports feed realized outcomes back into cumulative policy state.
let result = engine.apply_execution_report(&report);
for outcome in &result.account_pnls {
    eprintln!("account P&L outcome for {}", outcome.account_id);
}
for outcome in &result.account_adjustments {
    eprintln!(
        "account adjustment from group {}",
        outcome.policy_group_id.value()
    );
}
if !result.account_blocks.is_empty() {
    eprintln!("halt new orders until the blocked state is cleared");
}
```

</details>

## Caller Responsibilities

- Finalize every successful reservation exactly once.
- Keep the reservation alive until the host knows whether the order should
  keep consuming reserved state.
- Feed realized outcomes back through execution reports so cumulative
  controls stay aligned with external truth.

## Related Pages

- [Getting Started](Getting-Started): First end-to-end setup
- [Account Adjustments](Account-Adjustments): Non-trade (NTO) batch semantics
  and API
- [Policies](Policies): Built-in controls and custom policy hooks
- [Pre-Trade Lock](Pre-Trade-Lock): Persist the reservation lock and replay it
  on execution reports
- [Reject Codes](Reject-Codes): Standard business reject codes
- [Architecture](Architecture): Public integration model
