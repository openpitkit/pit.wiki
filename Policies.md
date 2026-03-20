<!-- markdownlint-disable MD033 -->
# Policies

Pit exposes two policy stages:

- `Start stage`: cheap checks that must see every request and do not need
  rollback support
- `Main stage`: deeper checks that may emit multiple rejects or register
  reversible mutations

Exact interface names differ by SDK and are listed in the language-specific
sections below.

## Built-in Policies

The current built-in policies are all start-stage policies.

### OrderValidationPolicy

Current behavior:

- Rejects zero quantity trade amount
- Rejects zero volume trade amount
- Allows missing `trade amount`
- Allows missing price
- Allows zero price
- Allows negative price

Required fields to populate:

- `Order`:
  `trade_amount`
- `Execution Report`:
  none

Rejects:

- Zero quantity
  Code: `InvalidFieldValue`
  Reason: `order quantity must be non-zero`
- Zero volume
  Code: `InvalidFieldValue`
  Reason: `order volume must be non-zero`

### PnlKillSwitchPolicy

Current behavior:

- Tracks realized P&L by settlement asset
- Triggers when realized P&L reaches or crosses the configured loss barrier
- Stays triggered until `reset_pnl` is called
- Requires a positive barrier
- Rejects orders immediately when the settlement asset has no configured
  barrier

Post-trade behavior:

- Uses the report settlement asset
- Starts from report `pnl`
- Accepts two valid ways to pass trading result:
  - Separate: `pnl` is net trading P&L before fees, `fee` is provided
    separately. The engine applies `fee` as a negative P&L contribution before
    the barrier check.
  - Combined: `pnl` already includes fees, `fee` returns `None` or `Fee::ZERO`.
    In that case the fee is not counted twice.
- If the report also includes a fee, the fee is applied as a negative P&L
  contribution before the barrier check

Required fields to populate:

- `Order`:
  `instrument`
- `Execution Report`:
  `instrument`, `pnl`, `fee`

Rejects:

- Missing barrier for the settlement asset
  Code: `RiskConfigurationMissing`
  Reason: `pnl barrier missing`
- Active kill switch
  Code: `PnlKillSwitchTriggered`
  Scope: `account`
  Reason: `pnl kill switch triggered`

### RateLimitPolicy

Current behavior:

- Counts `start stage` attempts inside a sliding time window
- Counts rejected attempts as well as successful ones
- Never rolls the counter back
- Drops expired timestamps when a new request arrives

Required fields to populate:

- `Order`:
  none
- `Execution Report`:
  none

Reject:

- Code: `RateLimitExceeded`
- Scope: `order`
- Reason: `rate limit exceeded`

### OrderSizeLimitPolicy

Current behavior:

- Configures limits per settlement asset
- Requires a configured limit for the order settlement asset
- Uses `volume` directly for notional checks when it is provided
- Derives notional from `|price| × quantity` when only quantity is provided
- Derives quantity from `volume / |price|` when only volume is provided
- Rejects with `OrderValueCalculationFailed` when `price` is needed but missing
- Returns a single combined reject when both quantity and notional exceed the
  configured limits

Required fields to populate:

- `Order`:
  `instrument`, `trade_amount`, `price`
- `Execution Report`:
  none

Rejects:

- Missing limit for the settlement asset
  Code: `RiskConfigurationMissing`
  Reason: `order size limit missing`
- Quantity exceeded
  Code: `OrderQtyExceedsLimit`
  Reason: `order quantity exceeded`
- Notional exceeded
  Code: `OrderNotionalExceedsLimit`
  Reason: `order notional exceeded`
- Missing `price` or failed size translation
  Code: `OrderValueCalculationFailed`
  Reason: `order value calculation failed`
- Both exceeded
  Code: `OrderExceedsLimit`
  Reason: `order size exceeded`

## Custom Policy API

Custom policy interfaces, callbacks, and language-specific examples moved to
[Policy API](Policy-API).

## Related Pages

- [Pre-trade Pipeline](Pre-trade-Pipeline): Request and reservation semantics
- [Policy API](Policy-API): Custom policy interfaces and examples
- [Domain Types](Domain-Types): Value types used by built-in and custom policies
- [Reject Codes](Reject-Codes): Standard business reject codes
- [Architecture](Architecture): Public integration model
