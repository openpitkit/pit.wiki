# Custom Rust Types

Pit's Rust SDK can work with caller-defined order and execution-report types.
Policies depend on capability traits such as `HasInstrument`, `HasTradeAmount`,
`HasOrderPrice`, `HasPnl`, and `HasFee`, so any type that provides the required
traits can be used with `Engine<O, R>`.

This page documents the two supported authoring styles for custom Rust types:

- manual `Has*` implementations,
- derive-based wrapper composition through `RequestFields`.

## Why Pit Uses Capability Traits Instead of One Giant Record

Pit targets latency-sensitive and resource-conscious systems. The SDK is meant
to fit into highly optimized trading code, not force every integration through
one giant order or report structure with every possible field.

The capability-trait approach exists so that:

- policies declare only the fields they actually need,
- host applications can carry only the data their own code path uses,
- custom project fields can live next to SDK fields without bloating the core
  model,
- wrapper composition stays cheap and explicit,
- the SDK can remain modular instead of centralizing every extension into one
  ever-growing public record type.

In practice this means a policy that only needs `HasTradeAmount` and
`HasOrderPrice` does not force the caller to provide `HasPnl`, `HasFee`,
position fields, or execution-report data just to satisfy a monolithic model.

That trade-off is the reason for the extra machinery around `Has*` traits and
`RequestFields`: more explicit composition in exchange for tighter contracts,
less unnecessary data, and better fit for optimized systems.

## Supported Derive Setup

The supported way to use derive macros is through the main crate feature:

```toml
openpit = { version = "X.X", features = ["derive"] }
```

This keeps `openpit` and `openpit-derive` in lockstep and exposes
`RequestFields` from the main crate namespace.

Direct dependency on `openpit-derive` is technically possible, but it is not
the supported integration path.

## Manual Field Implementations

Manual implementations are the most explicit option. They are appropriate when:

- you only need a small number of traits,
- your type layout does not follow the standard wrapper pattern,
- a field requires custom conversion logic.

Example:

```rust
use openpit::{HasInstrument, Instrument, RequestFieldAccessError};

struct MyOrder {
    instrument: Instrument,
}

impl HasInstrument for MyOrder {
    fn instrument(&self) -> Result<&Instrument, RequestFieldAccessError> {
        Ok(&self.instrument)
    }
}
```

For optional reference returns or conversions, implement the trait manually.
This is the correct approach for cases such as:

- converting `Option<T>` into `Option<&T>`,
- validating a field before returning it,
- computing a value instead of reading a field directly.

## Derive-Based Wrapper Composition

`RequestFields` reduces boilerplate for wrapper stacks that follow the SDK's
composition style.

Typical shape:

```rust
use openpit::RequestFields;

#[derive(RequestFields)]
struct WithMyOperation<T> {
    inner: T,
    #[openpit(HasInstrument, HasAccountId, HasTradeAmount, HasOrderPrice)]
    operation: openpit::OrderOperation,
}
```

Account-adjustment wrappers follow the same composition style as order/report
wrappers. Example:

```rust
use openpit::RequestFields;

#[derive(RequestFields)]
struct WithAccountAdjustmentAmount<T> {
    inner: T,
    #[openpit(
        HasAccountAdjustmentTotal,
        HasAccountAdjustmentReserved,
        HasAccountAdjustmentPending
    )]
    amount: openpit::AccountAdjustmentAmount,
}
```

In this pattern:

- `#[openpit(Has...)]` on a field generates direct implementations for the
  listed capability traits,
- the `inner` field is used for passthrough implementations for traits not
  mapped directly on the wrapper itself.

That means a wrapper can add new fields while preserving all previously
available capabilities from the inner type.

## Selecting the Inner Field

By default, `RequestFields` looks for a field literally named `inner`.

If your wrapper uses a different field name, mark it explicitly:

```rust
use openpit::RequestFields;

#[derive(RequestFields)]
struct WithMyOperation<T> {
    #[openpit(inner)]
    base: T,
    #[openpit(HasInstrument)]
    operation: openpit::OrderOperation,
}
```

If no `inner` field exists and no field is marked with `#[openpit(inner)]`,
compilation fails with a diagnostic.

## Attribute Syntax

`RequestFields` accepts only namespaced attributes:

```rust
#[openpit(HasInstrument, HasAccountId)]
```

and:

```rust
#[openpit(inner)]
```

Legacy syntax:

```rust
#[request_fields(...)]
```

is rejected on purpose. The derive emits a compile-time error that points to
`#[openpit(...)]`.

## How Passthrough Works

`RequestFields` is for wrapper composition, not for arbitrary structural
introspection.

The derive knows the `openpit` capability traits and generates trait impls
against the `openpit` API using absolute paths such as `::openpit::HasInstrument`.
This is an expected companion-crate relationship: the derive has no business
logic, but it does know the trait names, methods, and return types required by
the core crate.

Compatibility is guaranteed for the supported path where `RequestFields` is
re-exported from `openpit` under the `derive` feature and both crates move in
lockstep.

## Choosing Between Manual and Derive

Prefer manual implementations when:

- the type is not a wrapper,
- field access needs custom logic,
- only one or two traits are needed.

Prefer `RequestFields` when:

- you are building `With*` wrappers,
- you want to compose multiple layers,
- you want trait passthrough through the wrapper stack with minimal boilerplate.

## Related Pages

- [Getting Started](Getting-Started): first engine construction and end-to-end flow
- [Architecture](Architecture): public SDK surfaces and integration model
