# Architecture

Public architecture of OpenPit and its integration model.

## Design Goals

- `Embeddable`: no separate service, no network hop, no runtime requirement
- `Deterministic`: the same order, policy state, and policy set produce the
  same decision
- `Explicit finalization`: callers commit or roll back each reservation
- `Financially precise`: domain values use exact decimal semantics through
  `param` types

## Public API Areas

See [API Compatibility](API-Compatibility) for the public entry points,
including the modules for domain types, policies, and account adjustments.

## Engine

`Engine` coordinates the public pre-trade lifecycle:

1. Build an engine.
2. Run the `start stage`.
3. Execute the deferred request.
4. Finalize the reservation.
5. Apply post-trade feedback.
6. Optionally validate non-trade operation (NTO) batches through
   `apply account adjustments`.

Current engine behavior:

- Registered policy instance names must be unique across both stages. The
  instance name defaults to the policy name.
- Threading capability of the engine handle follows from the chosen sync
  policy. See [Threading Contract](Threading-Contract).
- A deferred request or reservation depends on the engine instance that
  created it.
- Account-adjustment batch validation is atomic: the first reject aborts the
  whole batch.

## Order, Execution Report and Account Adjustment Contracts

OpenPit currently exposes public integration models for orders, execution reports,
and non-trading account adjustments:

- C++ exposes fixed model value types and client-payload adapter templates:
  `openpit::model::Order`, `openpit::model::ExecutionReport`, and
  `openpit::pretrade::StartPolicyAdapter` /
  `openpit::pretrade::PolicyAdapter`. Adapter policies choose an explicit
  cast mode so dynamic-boundary checks are visible at the call site.
- Go exposes the engine in `go.openpit.dev/openpit`, public records in
  `go.openpit.dev/openpit/model`, and generic policy interfaces for
  caller-defined payloads.
- JavaScript and TypeScript expose `Engine` from `@openpit/engine` and
  order, execution report, and adjustment models from `@openpit/engine/model`.
- Python exposes fixed public record models:
  `openpit.Order`, `openpit.ExecutionReport`, and `openpit.AccountAdjustment`.
- Rust can evaluate caller-defined order and execution-report types directly
  when they implement the required capability traits. Order traits include
  `HasTradeAmount`, `HasOrderPrice`, `HasInstrument`, and `HasSide`. Report
  traits include `HasPnl`, `HasFee`, and `HasInstrument`. Policies declare
  only the traits they actually use, so a policy that only inspects trade
  amount and price requires `O: HasTradeAmount + HasOrderPrice` and is
  compatible with any order type that provides those two capabilities.
- C exposes POD views and opaque handles. Pair the generated header with
  the runtime from the same release.

All SDKs use the same staged flow and the same standard reject shape.

Language-specific custom-payload guidance is documented in the corresponding
[Custom Go Types](Custom-Go-Types), [Custom Python Types](Custom-Python-Types),
[Custom JS Types](Custom-JS-Types), [Custom Cpp Types](Custom-Cpp-Types), and
[Custom Rust Types](Custom-Rust-Types) pages.

## Two-Stage Pipeline

OpenPit separates early admission checks from main-stage checks that may
reserve state. The start stage collects rejects from all start hooks. An
effective reject prevents the request from reaching the main stage. A start
mark with `ReviewWithoutHold` also skips the main stage on an unconfirmed
order. When the main stage runs, it collects rejects across policies and
rolls back registered mutations on rejection.

See [Pre-trade Pipeline](Pre-trade-Pipeline) for the full lifecycle, return
types, and code examples.

## Account Adjustment Pipeline

`Account adjustment` validation runs as an atomic batch: deterministic
traversal by batch and policy registration order, first reject aborts,
all-or-nothing outcome.

See [Account Adjustments](Account-Adjustments) for the data model and
rollback rules.

## State Changes

A policy can reserve state during its check and register commit and rollback
callbacks. On success, the caller finalizes the reservation. A rollback
reverses the registered tentative changes. It does not refund a rate-limit
attempt or clear an account block. See [Policy API](Policy-API) for review,
dry-run, and drop-copy behavior.

## Current Boundaries

OpenPit is intentionally narrow:

- It is a pre-trade engine, not an OMS or EMS.
- It does not provide persistence or external data sources.
- It does not provide venue connectivity.
- Built-in policies may participate in the start, main, post-trade, and
  account-adjustment stages according to their state and reconciliation needs.

## Related Pages

- [Getting Started](Getting-Started): First engine construction
- [Custom Go Types](Custom-Go-Types): Typed Go client payloads
- [Custom Python Types](Custom-Python-Types): Python model subclasses
- [Custom JS Types](Custom-JS-Types): Typed JavaScript policy payloads
- [Custom Cpp Types](Custom-Cpp-Types): C++ polymorphic client payloads
- [Custom Rust Types](Custom-Rust-Types): Capability traits and wrapper authoring
- [Pre-trade Pipeline](Pre-trade-Pipeline): Request and reservation lifecycle
- [Account Adjustments](Account-Adjustments): Non-trade operation (NTO) batch
  model and semantics
- [Policies](Policies): Built-in controls and custom policy hooks
- [Domain Types](Domain-Types): Typed financial values used by the engine
