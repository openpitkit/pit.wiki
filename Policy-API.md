<!-- markdownlint-disable MD033 -->
# Policy API

Pit exposes custom policy hooks for two stages:

- `Start stage`: cheap checks that must run for every request
- `Main stage`: deeper checks that can emit one or more rejects and register
  reversible mutations

This page describes behavior first, then shows language-specific examples.

## Stage Contracts

- Start stage:
  returns one reject outcome or pass-through
- Main stage:
  can collect multiple rejects and register reversible mutations
- Main-stage context:
  provides read-only access to request data
- Main-stage mutations:
  are committed only when the full `execute request` step succeeds

For account-adjustment batch policy hooks, see
[Account Adjustments](Account-Adjustments).

## Rollback on Main-Stage Error

If at least one main-stage policy rejects, the engine does not return a
reservation and rolls back all registered mutations in reverse order.

Rollback order is deterministic:

- registration order for commit
- reverse registration order for rollback

### Example: Rollback Safety Pattern

This pattern is useful when one policy updates intermediate in-memory state and
another policy later rejects the same request.

<details>
<summary>Rust</summary>

```rust
use std::cell::RefCell;
use std::rc::Rc;
use std::str::FromStr;

use openpit::param::Volume;
use openpit::pretrade::{
    Context, Mutation, Mutations, Policy, Reject, RejectCode, RejectScope,
};

struct ReservePolicy {
    reserved: Rc<RefCell<Volume>>,
    next: Volume,
}

impl<O, R> Policy<O, R> for ReservePolicy {
    fn name(&self) -> &'static str {
        "ReservePolicy"
    }

    fn perform_pre_trade_check(
        &self,
        _ctx: &Context<'_, O>,
        mutations: &mut Mutations,
        _rejects: &mut Vec<Reject>,
    ) {
        let prev = *self.reserved.borrow();
        let commit_reserved = Rc::clone(&self.reserved);
        let rollback_reserved = Rc::clone(&self.reserved);
        let next = self.next;

        mutations.push(Mutation::new(
            move || {
                *commit_reserved.borrow_mut() = next;
            },
            move || {
                *rollback_reserved.borrow_mut() = prev;
            },
        ));
    }

    fn apply_execution_report(&self, _report: &R) -> bool {
        false
    }
}

struct RejectingPolicy;

impl<O, R> Policy<O, R> for RejectingPolicy {
    fn name(&self) -> &'static str {
        "RejectingPolicy"
    }

    fn perform_pre_trade_check(
        &self,
        _ctx: &Context<'_, O>,
        _mutations: &mut Mutations,
        rejects: &mut Vec<Reject>,
    ) {
        rejects.push(Reject::new(
            self.name(),
            RejectScope::Order,
            RejectCode::RiskLimitExceeded,
            "forced reject",
            "demonstrates rollback when a later policy fails",
        ));
    }

    fn apply_execution_report(&self, _report: &R) -> bool {
        false
    }
}
```

</details>

<details>
<summary>Python</summary>

```python
import typing

import openpit


class ReservePolicy(openpit.pretrade.Policy):
    @typing.override
    def __init__(self) -> None:
        self._reserved = openpit.param.Volume("0")

    @property
    @typing.override
    def name(self) -> str:
        return "ReservePolicy"

    @typing.override
    def perform_pre_trade_check(
        self,
        context: openpit.pretrade.PolicyContext,
    ) -> openpit.pretrade.PolicyDecision:
        assert context.order.operation is not None
        prev_reserved = self._reserved
        self._reserved = openpit.param.Volume("100")
        return openpit.pretrade.PolicyDecision.accept(
            mutations=[
                openpit.pretrade.Mutation(
                    commit=lambda: None,  # state already applied
                    rollback=lambda: setattr(self, "_reserved", prev_reserved),
                )
            ]
        )

    @typing.override
    def apply_execution_report(
        self,
        report: openpit.ExecutionReport,
    ) -> bool:
        _ = report
        return False


class RejectingPolicy(openpit.pretrade.Policy):
    @property
    @typing.override
    def name(self) -> str:
        return "RejectingPolicy"

    @typing.override
    def perform_pre_trade_check(
        self,
        context: openpit.pretrade.PolicyContext,
    ) -> openpit.pretrade.PolicyDecision:
        _ = context
        return openpit.pretrade.PolicyDecision.reject(
            rejects=[
                openpit.pretrade.PolicyReject(
                    code=openpit.pretrade.RejectCode.RISK_LIMIT_EXCEEDED,
                    reason="forced reject",
                    details="demonstrates rollback when a later policy fails",
                    scope=openpit.pretrade.RejectScope.ORDER,
                )
            ]
        )

    @typing.override
    def apply_execution_report(
        self,
        report: openpit.ExecutionReport,
    ) -> bool:
        _ = report
        return False
```

</details>

## Language Interfaces

<details>
<summary>Rust</summary>

Rust exposes first-class traits for custom policies and caller-defined order
contracts.

- Start-stage trait: `CheckPreTradeStartPolicy<O, R>`
- Main-stage trait: `Policy<O, R>`
- Main-stage callback receives:
  - `Context<'_, O>`
  - `Mutations`
  - `Vec<Reject>`

`Context` exposes the original order through `ctx.order()`.

</details>

<details>
<summary>Python</summary>

Python exposes matching high-level interfaces over record-style
`openpit.Order` and `openpit.ExecutionReport`:

- Start-stage class: `openpit.pretrade.CheckPreTradeStartPolicy`
- Main-stage class: `openpit.pretrade.Policy`

Business outcomes are returned, not raised:

- Start stage returns `PolicyReject | None`
- Main stage returns `PolicyDecision`

Main-stage Python policies can register:

- `Mutation(commit=callable, rollback=callable)`

</details>

## Example: Custom Main-Stage Policy

<details>
<summary>Rust</summary>

```rust
use openpit::param::{TradeAmount, Volume};
use openpit::pretrade::{Context, Mutations, Policy, Reject, RejectCode, RejectScope};
use openpit::{HasOrderPrice, HasTradeAmount};

struct NotionalCapPolicy {
    max_abs_notional: Volume,
}

impl<O, R> Policy<O, R> for NotionalCapPolicy
where
    O: HasTradeAmount + HasOrderPrice,
{
    fn name(&self) -> &'static str {
        "NotionalCapPolicy"
    }

    fn perform_pre_trade_check(
        &self,
        ctx: &Context<'_, O>,
        _mutations: &mut Mutations,
        rejects: &mut Vec<Reject>,
    ) {
        let order = ctx.order();
        let trade_amount = match order.trade_amount() {
            Ok(trade_amount) => trade_amount,
            Err(error) => {
                rejects.push(Reject::new(
                    <Self as Policy<O, R>>::name(self),
                    RejectScope::Order,
                    RejectCode::MissingRequiredField,
                    "required order field missing",
                    error.to_string(),
                ));
                return;
            }
        };
        let price = match order.price() {
            Ok(price) => price,
            Err(error) => {
                rejects.push(Reject::new(
                    <Self as Policy<O, R>>::name(self),
                    RejectScope::Order,
                    RejectCode::MissingRequiredField,
                    "required order field missing",
                    error.to_string(),
                ));
                return;
            }
        };
        let requested_notional = match (trade_amount, price) {
            (TradeAmount::Volume(volume), _) => volume,
            (TradeAmount::Quantity(quantity), Some(price)) => {
                match price.calculate_volume(quantity) {
                    Ok(v) => v,
                    Err(_) => {
                        rejects.push(Reject::new(
                            <Self as Policy<O, R>>::name(self),
                            RejectScope::Order,
                            RejectCode::OrderValueCalculationFailed,
                            "order value calculation failed",
                            "price and quantity could not be used to evaluate notional",
                        ));
                        return;
                    }
                }
            }
            (TradeAmount::Quantity(_), None) => {
                rejects.push(Reject::new(
                    <Self as Policy<O, R>>::name(self),
                    RejectScope::Order,
                    RejectCode::OrderValueCalculationFailed,
                    "order value calculation failed",
                    "price not provided for evaluating cash flow/notional/volume",
                ));
                return;
            }
            _ => {
                rejects.push(Reject::new(
                    <Self as Policy<O, R>>::name(self),
                    RejectScope::Order,
                    RejectCode::UnsupportedOrderType,
                    "unsupported order type",
                    "custom trade amount variant is not supported by this policy",
                ));
                return;
            }
        };

        if requested_notional > self.max_abs_notional {
            rejects.push(Reject::new(
                <Self as Policy<O, R>>::name(self),
                RejectScope::Order,
                RejectCode::RiskLimitExceeded,
                "strategy cap exceeded",
                format!(
                    "requested notional {}, max allowed: {}",
                    requested_notional, self.max_abs_notional
                ),
            ));
        }
    }

    fn apply_execution_report(&self, _report: &R) -> bool {
        false
    }
}
```

</details>

<details>
<summary>Python</summary>

```python
import typing

import openpit


class NotionalCapPolicy(openpit.pretrade.Policy):
    @typing.override
    def __init__(self, max_abs_notional: openpit.param.Volume) -> None:
        self._max_abs_notional = max_abs_notional

    @property
    @typing.override
    def name(self) -> str:
        return "NotionalCapPolicy"

    @typing.override
    def perform_pre_trade_check(
        self,
        context: openpit.pretrade.PolicyContext,
    ) -> openpit.pretrade.PolicyDecision:
        assert context.order.operation is not None
        trade_amount = context.order.operation.trade_amount
        if isinstance(trade_amount, openpit.param.Volume):
            requested_notional = trade_amount
        else:
            assert isinstance(trade_amount, openpit.param.Quantity)
            assert context.order.operation.price is not None
            requested_notional = context.order.operation.price.calculate_volume(
                trade_amount
            )

        if requested_notional > self._max_abs_notional:
            return openpit.pretrade.PolicyDecision.reject(
                rejects=[
                    openpit.pretrade.PolicyReject(
                        code=openpit.pretrade.RejectCode.RISK_LIMIT_EXCEEDED,
                        reason="strategy cap exceeded",
                        details=(
                            "requested notional "
                            f"{requested_notional.value}, "
                            f"max allowed: {self._max_abs_notional.value}"
                        ),
                        scope=openpit.pretrade.RejectScope.ORDER,
                    )
                ]
            )

        return openpit.pretrade.PolicyDecision.accept()

    @typing.override
    def apply_execution_report(
        self,
        report: openpit.ExecutionReport,
    ) -> bool:
        _ = report
        return False
```

</details>

## Custom `Order` and `Execution Report` Models

<details>
<summary>Rust</summary>

Rust project part uses capability traits (`Has*`) and can compose
`OrderOperation` with project-only fields plus `Deref` to inherit required
capabilities.

See [Custom Rust Types](Custom-Rust-Types) for the full companion derive setup,
manual trait implementations, and finer-grained wrapper composition of custom
order and execution-report models.

</details>

<details>
<summary>Python</summary>

Python custom models inherit from `openpit.Order` or `openpit.ExecutionReport`,
and the original subclass instance reaches policy callbacks unchanged.

</details>

## Related Pages

- [Policies](Policies): Built-in controls and policy catalog
- [Pre-trade Pipeline](Pre-trade-Pipeline): Request and reservation semantics
- [Account Adjustments](Account-Adjustments): Batch rollback semantics
- [Custom Rust Types](Custom-Rust-Types): Rust model composition patterns
