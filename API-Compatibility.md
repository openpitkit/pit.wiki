# API Compatibility

This wiki tracks development. When integrating a released SDK, use the
headers, examples, and package sources from the matching
[release tag](https://github.com/openpitkit/pit/tags). Rebuild native consumers
against that version and deploy the matching runtime. See
[Runtime Delivery](Runtime-Delivery) for overrides.

## What changes between releases

Before 1.0, minor releases can break existing integrations. Patch releases
carry fixes and small internal corrections.

Starting with 1.0, minor releases add compatible functionality and patch
releases fix bugs without changing the public API. When an interface needs
replacing, the old form stays available with a deprecation notice until a
major release. Only a major release can break compatibility.

## Public interfaces by language

Use the documented exports of the following packages and headers. A dependency
on generated implementation files, internal modules, or an unpublished crate
can break even in a patch release.

### Rust

Use the [`openpit` crate](https://docs.rs/openpit), its root exports and the
public modules under `marketdata`, `param`, `pretrade` (including `holdings` and
`policies`), and `storage`. Optional features include `serde`, `wasm-clock`, and
`derive`, which re-exports `RequestFields` from `openpit-derive`.

Use the built-in market-data synchronization modes. The
`marketdata::sealed` marker serves the binding implementation. The
`openpit-interop` and `openpit-ffi` crates are workspace internals.

### C

The [distributed header](https://github.com/openpitkit/pit/blob/main/bindings/c/openpit.h)
lists the C ABI for the development version. For a release, use its
`openpit.h` as the complete list of `openpit_*` functions, `OpenPit*` types,
`OpenPit<Type>_<Variant>` enum values such as `OpenPitSyncPolicy_Full`, and
`OPENPIT_*` constants. Follow the ownership and lifetime rules on each
declaration. See the [C reference](https://docs.openpit.dev/c-api/).

### C++

Include `<openpit/openpit.hpp>` or the individual installed headers under
`openpit/`. Use the declarations in the [C++ reference](https://docs.openpit.dev/cpp-api/).
Headers in `detail/` directories and names in `detail` namespaces are private.

### Go

Use the root of [`go.openpit.dev/openpit`](https://pkg.go.dev/go.openpit.dev/openpit)
and its `accountadjustment`, `accounts`, `asyncengine`, `configure`, `marketdata`,
`model`, `param`, `pkg/future`, `pkg/optional`, `pkg/ptr`, `pretrade`,
`pretrade/policies`, `reject`, and `tx` packages. Packages under `internal/`
belong to the implementation.

### Python

Import from [`openpit`](https://docs.openpit.dev/python-api/) and its
`account_adjustment`, `core`, `marketdata`, `param`, `pretrade`,
`pretrade.policies`, and `pretrade.policy` modules. Use the public names
re-exported by these modules. The native `_openpit` module and other
underscore-prefixed modules are private.

### JavaScript and TypeScript

Use [`@openpit/engine`](https://docs.openpit.dev/js-api/) and its exported
subpaths `/accountadjustment`, `/accounts`, `/core`, `/marketdata`, `/model`,
`/param`, `/pretrade`, `/pretrade/policies`, `/reject`, and `/tx`.
The package also exports `/package.json` for metadata. Importing files
directly from `dist/` or calling the generated WebAssembly glue bypasses
these entry points.

## Upgrading from 0.12 to 0.13

- **Execution reports.** `reserved_amount_before` replaces
  `remaining_reserved_quantity`, and its meaning changes. The old value was the
  quantity left after the report. Pass what was left before it, as a
  `TradeAmount` of the order's own kind: a quantity for an order sized by
  quantity, the unspent budget for an order sized by volume. See
  [Pre-Trade Lock](Pre-Trade-Lock#why-spot-funds-needs-it) for the formulas.
  - Rust: `HasReservedAmountBefore` in place of `HasRemainingReservedQuantity`,
    and the `reserved_amount_before` field of `ExecutionReportFillDetails`.
  - Python and C: `reserved_amount_before`.
  - JavaScript, TypeScript, and C++: `reservedAmountBefore`.
  - Go: `ReservedAmountBefore`, `SetReservedAmountBefore`, and
    `UnsetReservedAmountBefore`.
- **Money and quantity types.** `Price`, `Quantity`, `Volume`, `Notional`,
  `Pnl`, `Fee`, `CashFlow`, and `PositionSize` no longer take or return binary
  floats. Pass decimal strings, exact decimals, or integers, multiply and divide
  by integers, and read values back as decimals or strings. `Leverage` keeps its
  floating-point constructors. Removed:
  - Rust: `from_f64`, `from_f64_rounded`, `checked_mul_f64`, `checked_div_f64`,
    and `checked_rem_f64`.
  - Python: `from_float`, `from_float_rounded`, and conversion with `float()`.
    A `float` argument or operand raises `TypeError`.
  - JavaScript and TypeScript: `fromFloat` and `fromFloatRounded`. A fractional
    `number` operand throws `TypeError`.
  - Go: the `New...FromFloat` and `New...FromFloatRounded` constructors, `Float`,
    `CheckedMulFloat`, `CheckedDivFloat`, `CheckedRemFloat`, and
    `ErrInvalidFloat`.
  - C++: `FromDouble`, `FromDoubleRounded`, `ToDouble`, `CheckedMulFloat`,
    `CheckedDivFloat`, and `CheckedRemFloat`.
  - C: the `openpit_create_param_*_from_f64`,
    `openpit_create_param_*_from_f64_rounded`, `openpit_param_*_to_f64`, and
    `openpit_param_*_checked_*_f64` functions.
- **Go getters and helpers.** These calls also return an error. Handle it at
  each call:
  - `model`: `Side`, `PositionSide`, `PositionEffect`, `Mode`, `Leverage`,
    `ReduceOnly`, `ClosePosition`, `AutoBorrow`, `Confirmed`, `AlreadyHeld`, and
    `Values` on the groups that hold them.
  - `param`: `Side.Opposite`, `Side.Sign`, `PositionSide.Opposite`,
    `PositionSize.OpenQuantity`, `PositionSize.CloseQuantity`,
    `NewLeverageFromUint16`, `NewLeverageFromFloat32`, and `Choose` on
    `TradeAmount` and `AdjustmentAmount`.
  - `marketdata`: `Service.GetOptional`.

  The zero value of `optional.Bool` is now unset instead of false. Set
  `optional.False` where an omitted flag stood for an explicit false.
- **Reference book.** Keep instrument registration and ID lookup. The
  settlement-scheme API is removed:
  - Rust: `SettlementScheme`, `SettlementLag`, `SettlementUnit`,
    `UnknownReferenceBookInstrumentId`, and the `ReferenceBook` methods
    `set_settlement_scheme`, `clear_settlement_scheme`, and
    `settlement_scheme`.
  - Python: `SettlementScheme`, `SettlementLag`, `SettlementUnit`, and
    `UnknownReferenceBookInstrumentId` from `openpit.core`, and the
    `ReferenceBook` methods `set_settlement_scheme`, `clear_settlement_scheme`,
    and `settlement_scheme`.
  - JavaScript and TypeScript: `SettlementScheme`, `SettlementLag`,
    `SettlementUnit`, `UnknownReferenceBookInstrumentId`, and the
    `ReferenceBook` methods `setSettlementScheme`, `clearSettlementScheme`, and
    `settlementScheme`.
  - Go: `SettlementScheme`, `SettlementLag`, `SettlementUnit` with its
    `SettlementUnitBusinessDays` and `SettlementUnitCalendarDays` constants,
    `NewSettlementLag`, `NewSettlementScheme`, `UniformSettlementScheme`,
    `ErrReferenceBookUnknownInstrument`, `ErrInvalidSettlementUnit`, and the
    `ReferenceBook` methods `SetSettlementScheme`, `ClearSettlementScheme`, and
    `SettlementScheme`.
  - C++: `SettlementScheme`, `SettlementLag`, `SettlementUnit`,
    `ReferenceBookStatus`, `ReferenceBookSettlementSchemeResult`, and the
    `ReferenceBook` methods `SetSettlementScheme`, `ClearSettlementScheme`, and
    `SettlementSchemeFor`.
  - C: `OpenPitSettlementScheme`, `OpenPitSettlementLag`,
    `OpenPitSettlementUnit`, the `OPENPIT_SETTLEMENT_UNIT_*` constants,
    `OpenPitReferenceBookStatus` with its `OpenPitReferenceBookStatus_*`
    values, and
    `openpit_reference_book_set_settlement_scheme`,
    `openpit_reference_book_clear_settlement_scheme`, and
    `openpit_reference_book_get_settlement_scheme`.

  The reference book stored those values without scheduling delivery or
  payment. Applications that read them back must keep that metadata themselves.
- **Market data.** Keep the mode inherited from the engine or upgrade it
  with `FullSync()` in Go and C++ or `full_sync()` in Python. Remove
  `NoSync()` or `no_sync()` from builders that already have a mode. A standalone
  Go builder still needs an initial choice. See
  [Market Data](Market-Data#synchronization) for the concurrency requirements.
- **Python policies.** Replace `PolicyDecision` with
  `openpit.pretrade.PolicyPreTradeResult` in main-stage callbacks. To accept an
  order, return an empty iterable from the start stage and
  `PolicyPreTradeResult.accept()` from the main stage. `None` from either raises
  `TypeError`. From `apply_execution_report`, return a `PostTradeResult` or
  `None`: `False` no longer stands for `None`. See [Policy API](Policy-API).
- **Rust account outcomes.** `AccountOutcomeEntry` has a new public field,
  `short_proceeds`. Set it to `None` in policies that build entries without
  short-sale proceeds.
- **C and C++.** Rebuild consumers against the 0.13.0 headers and native
  runtime. The layout of public structures has changed.
