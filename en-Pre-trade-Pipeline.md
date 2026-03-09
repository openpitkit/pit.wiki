# Pre-trade Pipeline

This page describes the lifecycle of a single order through the Pit engine and
the contract that the caller must honor around `Request`, `Reservation`, and
post-trade feedback.

## Why pre-trade matters

Pre-trade controls run before an order is submitted to a venue. Once a trade is
accepted or executed, most financial consequences are already locked in.

Pit therefore focuses on the admission decision: should this order be allowed
to leave the application at all, and if yes, what state must be reserved until
the caller knows the actual execution outcome?

## Lifecycle overview

```text
engine.start_pre_trade(order)
  ├── for each CheckPreTradeStartPolicy:
  │     check_pre_trade_start(order)
  │
  ├── notional = price × quantity
  │
  └── Ok(Request)

request.execute()
  ├── for each Policy:
  │     perform_pre_trade_check(ctx, mutations, rejects)
  │
  ├── if rejects not empty:
  │     rollback mutations in reverse order
  │     Err(Vec<Reject>)
  │
  └── Ok(Reservation)

reservation.commit()    → apply commit mutations
reservation.rollback()  → apply rollback mutations
Drop(reservation)       → automatic rollback if not finalized

engine.apply_execution_report(report)
  └── for each policy: apply_execution_report(report)
```

## Order

`Order` represents a limit order submitted for checking.

| Field | Type | Meaning |
| --- | --- | --- |
| `instrument` | `Instrument` | What is traded and how cash settlement works |
| `side` | `Side` | Buy or sell |
| `quantity` | `Quantity` | Size in units of the underlying asset |
| `price` | `Price` | Limit price per one unit |

Market orders are not part of the current SDK surface, so `price` is always
required.

## Instrument

`Instrument` separates the traded asset from the settlement asset.

- **Underlying asset**: the asset whose units change position, for example
  `AAPL`.
- **Settlement asset**: the asset in which money moves, fees are charged, and
  P&L is measured, for example `USD`.

This distinction is routine for domain professionals and essential for
integrators: most risk limits in Pit are defined against the settlement asset,
not against the underlying asset symbol.

## Notional

The engine computes order notional after the start stage passes and before the
main stage is made available. Operationally, this is the monetary size of the
order.

- Absolute notional is `|price| × quantity`.
- In `Context::notional`, the engine exposes the result as a signed
  `CashFlow`: negative for buys, positive for sells.

If notional calculation fails for a very large order, `start_pre_trade()`
returns a `Reject` from the `"Engine"` policy with reason
`"order notional overflow"` and details describing the requested price and
quantity.

## Request

`Request` is a single-use capability returned by `start_pre_trade()`.

It exists for a practical reason: an application may want to perform other
lightweight work after fast admission checks pass, but before it commits to the
heavier stateful checks.

Examples include:

- venue reachability checks;
- request enrichment or logging;
- correlation with the host order lifecycle.

Calling `Request::execute()` consumes the request. It cannot be reused.
The request does not expose the order, the notional, or the engine API back to
the caller.

## Main-stage execution

`Request::execute()` runs all registered main-stage policies.

- All policies run, even if an earlier policy already rejected the order.
- Policies emit rejects into a shared list.
- Policies register reversible mutations through `Mutations`.

If at least one reject is emitted, the engine rolls the collected mutations
back in reverse order and returns `Err(Vec<Reject>)`.

## Reservation

`Reservation` is the caller-visible handle for reserved state.

- `commit()` makes the reservation permanent inside the engine.
- `rollback()` reverts it explicitly.
- dropping the reservation without either call rolls it back automatically.
- commit mutations apply in registration order; rollback mutations apply in
  reverse order.

Calling `commit()` or `rollback()` twice is a bug in the caller and panics.

## Reject

Each rejection contains:

| Field | Type | Meaning |
| --- | --- | --- |
| `code` | `RejectCode` | Standard reject code |
| `reason` | `String` | Human-readable reject type |
| `details` | `String` | Concrete case details |
| `policy` | `&'static str` | Policy that produced the reject |
| `scope` | `RejectScope` | Scope of the reject |

`RejectScope` has two operational meanings:

- `Order`: only the current order is rejected; the engine remains usable.
- `Account`: the engine signals an account-level condition, such as a
  kill switch.

Pit reports the signal; the application decides what account-level stop means
in its own workflow.

### Reject codes

| `RejectCode` | Meaning |
| --- | --- |
| `MissingRequiredField` | A mandatory order field was not provided. |
| `InvalidFieldFormat` | A field format is syntactically invalid. |
| `InvalidFieldValue` | A field value is outside accepted domain values. |
| `UnsupportedOrderType` | The order type is not supported. |
| `UnsupportedTimeInForce` | The time-in-force value is not supported. |
| `UnsupportedOrderAttribute` | A requested order attribute is unsupported. |
| `DuplicateClientOrderId` | Client order ID is already in use. |
| `TooLateToEnter` | Order arrival is outside the allowed entry window. |
| `ExchangeClosed` | Venue session is closed for trading. |
| `UnknownInstrument` | Instrument identifier is not recognized. |
| `UnknownAccount` | Account identifier is not recognized. |
| `UnknownVenue` | Venue identifier is not recognized. |
| `UnknownClearingAccount` | Clearing account is not recognized. |
| `UnknownCollateralAsset` | Collateral asset is not recognized. |
| `InsufficientFunds` | Available cash is not sufficient for this order. |
| `InsufficientMargin` | Margin is insufficient for this order. |
| `InsufficientPosition` | Position inventory is insufficient for this order. |
| `CreditLimitExceeded` | Credit limit is exceeded. |
| `RiskLimitExceeded` | A generic risk limit is exceeded. |
| `OrderExceedsLimit` | Multiple size limits are exceeded by one order. |
| `OrderQtyExceedsLimit` | Quantity limit is exceeded. |
| `OrderNotionalExceedsLimit` | Notional limit is exceeded. |
| `PositionLimitExceeded` | Position limit is exceeded. |
| `ConcentrationLimitExceeded` | Concentration limit is exceeded. |
| `LeverageLimitExceeded` | Leverage limit is exceeded. |
| `RateLimitExceeded` | Rate limit for order submissions is exceeded. |
| `PnlKillSwitchTriggered` | PnL-based kill switch is currently triggered. |
| `AccountBlocked` | Account is blocked from trading. |
| `AccountNotAuthorized` | Account is not authorized to place this order. |
| `ComplianceRestriction` | Compliance rule forbids this order. |
| `InstrumentRestricted` | Instrument is restricted for this account or venue. |
| `JurisdictionRestriction` | Jurisdictional restriction forbids this order. |
| `WashTradePrevention` | Wash-trade prevention blocked this order. |
| `SelfMatchPrevention` | Self-match prevention blocked this order. |
| `ShortSaleRestriction` | Short-sale restriction blocked this order. |
| `RiskConfigurationMissing` | Required risk configuration is missing. |
| `ReferenceDataUnavailable` | Required reference data is unavailable. |
| `OrderValueCalculationFailed` | Order value could not be calculated. |
| `SystemUnavailable` | Risk system is temporarily unavailable. |
| `Other` | Reject reason does not fit a more specific code. |

## Execution report

After the trade outcome is known, the application calls
`apply_execution_report()` with an `ExecutionReport`.

| Field | Type | Meaning |
| --- | --- | --- |
| `instrument` | `Instrument` | Instrument that was executed |
| `pnl` | `Pnl` | Realized P&L of that execution |
| `fee` | `Fee` | Explicit fee or rebate |

In the current release, policy logic treats `pnl` as the effective realized
outcome. Use `Fee::ZERO` when the fee is already folded into `pnl`.

The returned `PostTradeResult::kill_switch_triggered` flag is `true` if at
least one policy reported a kill-switch condition while processing the report.

## Caller responsibilities

Pit owns the risk state machine. The host platform still owns the operational
lifecycle around it.

- Keep the `Reservation` alive until the platform knows whether the order
  should continue to consume reserved state.
- Call `commit()` only when the host system has reached the point where the
  reservation must remain in force.
- Call `rollback()` when the order never reached that point or must be undone.
- Feed realized outcomes back through `ExecutionReport`; otherwise cumulative
  policies will drift away from external truth.

## Related pages

- [Architecture](en-Architecture) — engine model and mutation system
- [Policies](en-Policies) — built-in policy behavior
- [Domain Types](en-Domain-Types) — meanings of `Pnl`, `CashFlow`, `Fee`, and
  other values
