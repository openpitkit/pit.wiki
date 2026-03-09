# Policies

This page explains how Pit policy stages differ, what the built-in policies do
today, and where custom policy logic fits.

## Choosing a stage

Pit has two policy traits with different operational semantics.

### CheckPreTradeStartPolicy

Runs inside `start_pre_trade()`. Use it for fast controls that must observe
every request and do not need rollback support.

- execution stops at the first reject;
- state changes are never rolled back;
- the policy can still receive post-trade feedback through
  `apply_execution_report()`.

Typical use cases:

- kill switches;
- rate limiting;
- stateless fat-finger filters.

### Policy

Runs inside `Request::execute()`. Use it for deeper checks that may need to
reserve or mutate engine state.

- all registered policies run, even after earlier rejects;
- mutations are collected as commit/rollback pairs;
- the engine applies or reverts those mutations atomically after the stage.

Typical use cases:

- buying-power reservations;
- position or concentration checks;
- margin-style controls.

## Current built-ins

The current SDK ships built-in start-stage policies. There are no built-in
main-stage policies yet.

That is an explicit scope choice, not an architectural limitation: Pit already
supports custom main-stage policies for platforms that need more stateful
controls today.

### OrderValidationPolicy

`openpit::pretrade::policies::OrderValidationPolicy`

Implements `CheckPreTradeStartPolicy`.

#### OrderValidation purpose

Performs lightweight structural checks for the incoming order.

The current rule set is intentionally minimal:

- quantity must be non-zero;
- zero price is allowed;
- negative price is allowed.

#### OrderValidation configuration

```rust
use openpit::pretrade::policies::OrderValidationPolicy;

let policy = OrderValidationPolicy::new();
```

#### OrderValidation rejects

- Zero quantity:
  Scope: `Order`
  Code: `InvalidFieldValue`
  Reason: `order quantity must be non-zero`
  Details example: `requested quantity 0 is not allowed`

### PnlKillSwitchPolicy

`openpit::pretrade::policies::PnlKillSwitchPolicy`

Implements `CheckPreTradeStartPolicy`.

#### PnlKillSwitch purpose

Stops further trading when accumulated realized losses in a settlement asset
reach or cross a configured barrier.

#### PnlKillSwitch operational behavior

- barriers are tracked per settlement asset;
- realized P&L is accumulated per settlement asset;
- once triggered, the kill switch stays triggered until `reset_pnl()` is
  called explicitly;
- barrier must be a positive value representing the maximum tolerable loss;
  the constructor validates that the barrier is greater than zero;
- an asset without a configured barrier is rejected immediately.

#### Why PnlKillSwitch matters

For an algorithmic desk, the control is not about rejecting one bad order. It
is about signalling that the account is in a state where further automated
trading should stop until the host workflow decides otherwise.

#### PnlKillSwitch configuration

```rust
use openpit::param::{Asset, Pnl};
use openpit::pretrade::policies::PnlKillSwitchPolicy;

let policy = PnlKillSwitchPolicy::new(
    (
        Asset::new("USD").expect("asset code must be valid"),
        Pnl::from_str("500").expect("valid literal"),
    ),
    [],
);
```

#### PnlKillSwitch rejects

- No barrier for settlement asset:
  Scope: `Order`
  Code: `RiskConfigurationMissing`
  Reason: `pnl barrier missing`
  Details example: `settlement asset USD has no configured loss barrier`
- Kill switch already triggered:
  Scope: `Account`
  Code: `PnlKillSwitchTriggered`
  Reason: `pnl kill switch triggered`
  Details example:
  `realized pnl -120, max allowed loss: 100, settlement asset USD`

### RateLimitPolicy

`openpit::pretrade::policies::RateLimitPolicy`

Implements `CheckPreTradeStartPolicy`.

#### RateLimit purpose

Limits the number of `start_pre_trade()` attempts in a sliding time window.

#### RateLimit operational behavior

- the window is sliding, not calendar-aligned;
- every request attempt counts, including rejected ones;
- the counter is never rolled back;
- expired timestamps are dropped on each new request.

#### Why RateLimit matters

In practice, a rate limit is less about market microstructure and more about
containment of software failure modes: runaway loops, duplicate submissions,
broken retries, or unexpected strategy fan-out.

#### RateLimit configuration

```rust
use std::time::Duration;
use openpit::pretrade::policies::RateLimitPolicy;

let policy = RateLimitPolicy::new(100, Duration::from_secs(1));
```

#### RateLimit rejects

- Window is full:
  Scope: `Order`
  Code: `RateLimitExceeded`
  Reason: `rate limit exceeded`
  Details example: `submitted 3 orders in 1s window, max allowed: 2`

### OrderSizeLimitPolicy

`openpit::pretrade::policies::OrderSizeLimitPolicy`

Implements `CheckPreTradeStartPolicy`.

#### OrderSizeLimit purpose

Rejects orders that are too large for the configured settlement asset.

The policy checks two dimensions independently:

- `Quantity`: units of the underlying asset;
- `Volume`: monetary notional of the order.

#### OrderSizeLimit operational behavior

- limits are configured per settlement asset;
- an asset without a configured limit is rejected immediately;
- notional overflow is treated as a notional violation;
- if both quantity and notional exceed limits, the policy returns one reject
  with a shared reason and both facts in `details`.

#### OrderSizeLimit configuration

```rust
use openpit::param::{Asset, Quantity, Volume};
use openpit::pretrade::policies::{OrderSizeLimit, OrderSizeLimitPolicy};

let policy = OrderSizeLimitPolicy::new(
    OrderSizeLimit {
        settlement_asset: Asset::new("USD").expect("asset code must be valid"),
        max_quantity: Quantity::from_str("500").expect("valid literal"),
        max_notional: Volume::from_str("100000").expect("valid literal"),
    },
    [],
);
```

#### OrderSizeLimit rejects

- No limit for settlement asset:
  Scope: `Order`
  Code: `RiskConfigurationMissing`
  Reason: `order size limit missing`
  Details example: `settlement asset USD has no configured limit`
- Quantity exceeds limit:
  Scope: `Order`
  Code: `OrderQtyExceedsLimit`
  Reason: `order quantity exceeded`
  Details example: `requested 11, max allowed: 10`
- Notional exceeds limit:
  Scope: `Order`
  Code: `OrderNotionalExceedsLimit`
  Reason: `order notional exceeded`
  Details example: `requested 1010, max allowed: 1000`
- Both limits exceeded:
  Scope: `Order`
  Code: `OrderExceedsLimit`
  Reason: `order size exceeded`
  Details example:
  requested quantity 11, max allowed: 10;
  requested notional 1100, max allowed: 1000

## Implementing a custom policy

### Example start-stage policy

```rust
use openpit::pretrade::{CheckPreTradeStartPolicy, Reject, RejectCode, RejectScope};
use openpit::Order;

struct SessionPolicy {
    active: std::cell::Cell<bool>,
}

impl CheckPreTradeStartPolicy for SessionPolicy {
    fn name(&self) -> &'static str {
        "SessionPolicy"
    }

    fn check_pre_trade_start(&self, _order: &Order) -> Result<(), Reject> {
        if !self.active.get() {
            return Err(Reject::new(
                self.name(),
                RejectScope::Account,
                RejectCode::SystemUnavailable,
                "session inactive",
                "trading session is closed",
            ));
        }
        Ok(())
    }
}
```

### Example main-stage policy

```rust
use openpit::pretrade::{Context, Mutations, Policy, Reject, RejectCode};

struct NotionalCapPolicy {
    cap: openpit::param::Volume,
}

impl Policy for NotionalCapPolicy {
    fn name(&self) -> &'static str {
        "NotionalCapPolicy"
    }

    fn perform_pre_trade_check(
        &self,
        ctx: &Context<'_>,
        _mutations: &mut Mutations,
        rejects: &mut Vec<Reject>,
    ) {
        let abs = ctx.notional().to_decimal().abs();
        if abs > self.cap.to_decimal() {
            rejects.push(Reject::new(
                self.name(),
                openpit::pretrade::RejectScope::Order,
                RejectCode::OrderNotionalExceedsLimit,
                "notional cap exceeded",
                format!("requested {}, max allowed: {}", abs, self.cap),
            ));
        }
    }
}
```

Policy names must be unique within one engine instance. Use each policy
`TYPE::NAME` constant for static comparisons, and keep runtime `name()` values
aligned with that constant.

## Python custom policy API

Python bindings expose the same two-stage model for user strategies:

- `openpit.pretrade.CheckPreTradeStartPolicy`
- `openpit.pretrade.Policy`

Main supporting types:

- `openpit.pretrade.PolicyContext`
- `openpit.pretrade.PolicyDecision`
- `openpit.pretrade.PolicyReject`
- `openpit.pretrade.Mutation`
- `openpit.pretrade.RiskMutation`

Example main-stage strategy:

```python
import decimal
import typing

import openpit


class NotionalCapPolicy(openpit.pretrade.Policy):
    def __init__(self, max_abs_notional: str) -> None:
        self._max_abs_notional = decimal.Decimal(max_abs_notional)

    @property
    @typing.override
    def name(self) -> str:
        return "NotionalCapPolicy"

    @typing.override
    def perform_pre_trade_check(
        self,
        context: openpit.pretrade.PolicyContext
    ) -> openpit.pretrade.PolicyDecision:
        requested = decimal.Decimal(context.notional).copy_abs()
        if requested > self._max_abs_notional:
            return openpit.pretrade.PolicyDecision.reject(
                rejects=[
                    openpit.pretrade.PolicyReject(
                        code=openpit.pretrade.RejectCode.RISK_LIMIT_EXCEEDED,
                        reason="strategy cap exceeded",
                        details=(
                            f"requested notional {requested}, "
                            f"max allowed: {self._max_abs_notional}"
                        ),
                        scope="order",
                    )
                ]
            )
        return openpit.pretrade.PolicyDecision.accept()

    @typing.override
    def apply_execution_report(
        self,
        report: openpit.pretrade.ExecutionReport,
    ) -> bool:
        return False
```

Python callback errors (invalid return shape, raised exception, wrong
attributes) are treated as runtime failures and raised as Python exceptions.
Normal business rejects are returned via `StartPreTradeResult` and
`ExecuteResult` instead of exceptions.

## Related pages

- [Architecture](en-Architecture) — engine boundaries and mutation model
- [Pre-trade Pipeline](en-Pre-trade-Pipeline) — where policies run in the order
  lifecycle
