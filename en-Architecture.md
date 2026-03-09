# Architecture

This page describes the current public architecture of Pit as implemented in
the `openpit` Rust crate and the surrounding workspace.

## Design goals

- **Embeddable**: no network hop, no separate service, no runtime requirement.
- **Deterministic**: the same input and policy state produce the same decision.
- **Fail-safe by default**: reservations roll back automatically if the caller
  drops them without explicit finalization.
- **Financially precise**: domain values use exact decimal arithmetic rather
  than binary floating-point math.

## Workspace layout

```text
pit (workspace)
├── crates/openpit   — public Rust SDK
└── crates/pit-ffi   — internal, non-published C ABI bridge
```

Today, `openpit` is the actual public SDK surface. `pit-ffi` exists for bridge
work, but it is not yet a finished cross-language product surface.

## Public namespaces in `openpit`

- `openpit::param`: domain value types such as `Price`, `Pnl`, `Asset`, and
  `Quantity`
- `openpit::core`: foundational trading entities such as `Order` and
  `Instrument`
- `openpit::pretrade`: policy traits, rejects, requests, reservations, reports,
  and built-in policy namespace
- crate root: re-exports `Engine`, `EngineBuilder`, `EngineBuildError`,
  `Order`, and `Instrument`

## Relevant module structure

The public API is intentionally small, but the crate is split into explicit
modules so that responsibilities stay clear.

```text
openpit
├── core/
│   ├── engine.rs            — Engine, EngineBuilder, internal state
│   ├── instrument.rs        — Instrument
│   └── order.rs             — Order
├── param/
│   ├── mod.rs               — shared error model and rounding
│   ├── asset.rs             — Asset
│   ├── cash_flow.rs         — CashFlow
│   ├── fee.rs               — Fee
│   ├── pnl.rs               — Pnl
│   ├── position_size.rs     — PositionSize
│   ├── price.rs             — Price
│   ├── quantity.rs          — Quantity
│   ├── side.rs              — Side
│   └── volume.rs            — Volume
└── pretrade/
    ├── context.rs           — read-only main-stage context
    ├── policies/
    │   ├── order_size_limit.rs  — OrderSizeLimitPolicy
    │   ├── order_validation.rs  — OrderValidationPolicy
    │   ├── pnl_killswitch.rs    — PnlKillSwitchPolicy
    │   └── rate_limit.rs        — RateLimitPolicy
    ├── mutations.rs         — Mutation, Mutations, RiskMutation
    ├── policy.rs            — CheckPreTradeStartPolicy, Policy
    ├── reject.rs            — Reject, RejectScope, RejectCode
    ├── report.rs            — ExecutionReport, PostTradeResult
    ├── request.rs           — Request
    ├── reservation.rs       — Reservation
    ├── handles.rs           — internal capability handles
    └── start_pre_trade_time.rs — internal time source wrapper
```

## Engine

`Engine` is the coordinator of the pre-trade pipeline. It owns:

- the ordered list of start-stage policies;
- the ordered list of main-stage policies;
- the internal state that policies can read or mutate indirectly.

Policy names must be unique across both stages. `EngineBuilder::build()`
returns `EngineBuildError::DuplicatePolicyName` if the same policy name appears
more than once.

`Engine` is created through `Engine::builder()` / `EngineBuilder::new()`.
`EngineBuilder` also implements `Default`, so `EngineBuilder::default()` is
available. The builder may produce an empty engine with no policies.

The engine is **not thread-safe**. If a platform shares it across threads, the
platform must provide synchronization outside the SDK.

Internally, engine state lives behind `Rc<RefCell<EngineInner>>`. Deferred
`Request` and `Reservation` handles keep only capability objects, and those
objects reach back into the engine through `Weak<RefCell<EngineInner>>`.
This preserves capability isolation: the caller cannot recover the engine API
from a request or reservation.

**Lifetime contract**: `Engine` must outlive all `Request` and `Reservation`
objects derived from it. If the engine is dropped while a request or
reservation is still alive, executing or finalizing that handle returns an
error. Dropping a `Reservation` after the engine is gone is a silent no-op
because rollback into a dead engine is meaningless.

## Two-stage pipeline

Pit separates fast admission filters from heavier checks that may reserve
state.

```text
Order
  │
  ▼
start_pre_trade()        ← start-stage policies
  │
  ├─ Reject              ← first reject stops the stage
  │
  ▼
Request                  ← deferred capability object
  │
  ▼
Request::execute()       ← main-stage policies
  │
  ├─ Vec<Reject>         ← all rejects collected
  │                        and mutations rolled back
  ▼
Reservation              ← reserved state awaiting finalization
  │
  ├─ commit()            ← keep the reservation
  └─ rollback()          ← revert the reservation
```

This split matters operationally:

- start-stage policies are appropriate for controls that must observe every
  request and do not need rollback semantics;
- main-stage policies are appropriate for checks that may reserve buying power,
  notional, or other internal state that must be undone if a later check fails.

## Mutation system

Main-stage policies do not write engine state directly. Instead, they register
`Mutation` pairs:

- a commit mutation, applied when the caller commits the reservation;
- a rollback mutation, applied when the reservation is rolled back or when the
  stage rejects.

The engine applies rollback mutations in reverse order. This prevents one
rejected policy from leaving partially committed state behind.

Current `RiskMutation` variants are:

- `ReserveNotional { asset, amount }`: adjust reserved notional for a
  settlement asset
- `SetKillSwitch { id, enabled }`: toggle a named kill-switch flag

The mutation set is intentionally closed. Extensibility happens at the policy
level, while the engine keeps ownership of the actual state machine.

Current mutations are set-based actions, not an open-ended delta language.
`SetKillSwitch` writes an explicit boolean state, and `ReserveNotional` writes
the reservation amount chosen by the engine workflow.

## Current boundaries

Pit is intentionally narrow in scope.

- It is a pre-trade engine, not an OMS or EMS.
- It does not own persistence or external data sources.
- It does not model venue-specific market connectivity.
- It currently ships a small set of start-stage built-ins and leaves deeper
  controls, such as margin or concentration checks, to custom policies or
  future releases.

## Related pages

- [Getting Started](en-Getting-Started) — first engine construction
- [Pre-trade Pipeline](en-Pre-trade-Pipeline) — lifecycle and caller contract
- [Policies](en-Policies) — behavior of the policy layer
- [Domain Types](en-Domain-Types) — typed financial values used by the engine
