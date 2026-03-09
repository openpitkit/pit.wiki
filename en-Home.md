# Pit: Pre-trade Integrity Toolkit

Pit is an embeddable, in-memory pre-trade risk SDK for trading systems.
It evaluates an order before the order reaches a broker, exchange, or other
venue and returns a deterministic decision together with the state changes that
must be committed or rolled back by the caller.

## What problem Pit solves

Every outbound order carries immediate financial risk. In production trading
systems, the order should pass a pre-trade control layer before it leaves the
application.

Typical controls include:

- daily realized-loss barriers;
- order-rate throttles that catch runaway strategies and software loops;
- per-order quantity and notional limits.

Pit provides that layer as a library, not as a remote service. The current
engine is designed for low-latency embedding into an existing platform, where
the caller already owns market connectivity, position storage, and execution
workflows.

## Domain terms used in this wiki

This wiki uses trading terminology precisely, but each core term is kept
operational for readers coming from general backend or platform engineering.

- **Venue**: the destination where the order is sent, such as an exchange or a
  broker API.
- **Settlement asset**: the asset in which cash flow, P&L, and fees are
  measured. For `AAPL` traded in USD, the settlement asset is `USD`.
- **Notional**: the gross monetary size of an order, computed as
  `|price| × quantity`.
- **Realized P&L**: profit or loss from completed executions, as opposed to
  unrealized mark-to-market movement.
- **Kill switch**: an account-level stop condition that blocks further trading
  until the application explicitly resets it.

## How the engine works

Pit models order admission as a two-stage pipeline with an explicit
finalization contract.

1. **Start stage**: lightweight per-request policies run first. The stage
   stops on the first reject.
2. **Deferred request**: if the start stage passes, the caller receives a
   `Request` object that represents the heavier stage but has not executed it
   yet.
3. **Main stage**: `Request::execute()` runs the deeper policies. These
   policies can register mutations that reserve state.
4. **Reservation**: if the main stage passes, the caller receives a
   `Reservation`. The reservation must be finalized exactly once with
   `commit()` or `rollback()`.
5. **Post-trade feedback**: after an execution is known, the caller sends an
   `ExecutionReport` back into the engine so that cumulative policies can
   update their state.

If the caller drops a `Reservation` without finalizing it, Pit rolls the
reservation back automatically.

## Current scope

The current public Rust SDK (`openpit`) focuses on a small but production-grade
core:

- deterministic, in-memory pre-trade admission;
- typed financial values with exact decimal arithmetic;
- built-in start-stage policies for realized-loss kill switch, rate limiting,
  and per-order size limits;
- extension points for custom start-stage and main-stage policies.

The current scope does **not** include:

- order routing or venue connectivity;
- persistence of positions, balances, or reservations;
- market data normalization;
- a published stable non-Rust SDK.

The workspace also contains `pit-ffi`, but that crate is currently an internal,
non-published C ABI bridge rather than a finished public SDK surface.

## Repository layout

- `openpitkit/pit`: Rust workspace with `openpit` and the internal `pit-ffi`
  bridge, licensed under Apache 2.0

## Wiki pages

### English

- [Home](en-Home) — this page
- [Getting Started](en-Getting-Started) — first integration and request flow
- [Architecture](en-Architecture) — crate layout, engine model, mutation system
- [Pre-trade Pipeline](en-Pre-trade-Pipeline) — lifecycle of a single order
- [Policies](en-Policies) — built-in policy behavior and extension points
- [Domain Types](en-Domain-Types) — typed financial values used by the SDK

### Russian

- [Главная](ru-Home) — overview in Russian
- [Начало работы](ru-Getting-Started) — first integration in Russian
- [Архитектура](ru-Architecture) — architecture in Russian
- [Пайплайн pre-trade](ru-Pre-trade-Pipeline) — request lifecycle in Russian
- [Политики](ru-Policies) — policy reference in Russian
- [Доменные типы](ru-Domain-Types) — value types in Russian

## Source of truth

This wiki is a derived view. Authoritative technical details live in:

- the code and rustdoc in `openpitkit/pit`;
- the project documents in `pit.git/doc/`.
