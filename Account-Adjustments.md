<!-- markdownlint-disable MD033 -->
# Account Adjustments

`Account adjustment` models non-trade operations (NTO): direct state corrections
that do not originate from order execution.

Typical examples:

- Initial account load
- Balance top-up or withdrawal
- Position correction after corporate action
- Settlement/funding transfer represented as an explicit adjustment batch

## Balance vs Position Operations

- `Account adjustment balance operation`: physical asset balance correction for
  one `asset`
- `Account adjustment position operation`: derivatives-like position
  correction for one `instrument + collateral_asset`

Both forms may include optional amount and bounds groups:

- `Account adjustment amount`: `total`, `reserved`, `pending`
- `Account adjustment bounds`: inclusive lower/upper constraints for each amount
  field

## Batch Semantics

`Apply account adjustments` validates the input as an
atomic batch:

- Evaluation order is deterministic:
  per-adjustment slice order and per-policy registration order
- Validation stops on first reject
- Outcome is all-or-nothing: a reject means the full batch is rejected
- On reject, caller receives `failed index` and the policy reject payload

Operational guidance:

- If external logic needs to correct policy-related state while the engine is
  active, prefer `apply account adjustments` over direct parallel mutation of
  custom-policy fields.
- Direct parallel access to custom-policy state still requires host-side
  synchronization.

## Examples

Go:

```go
accountID := param.NewAccountIDFromU64(99224416)

usd, err := param.NewAsset("USD")
if err != nil {
  panic(err)
}
spx, err := param.NewAsset("SPX")
if err != nil {
  panic(err)
}
entryPrice, _ := param.NewPrice("95000")
totalCash, _ := param.NewPositionSize("10000")
totalPosition, _ := param.NewPositionSize("-3")

adjustments := []openpit.AccountAdjustment{
  {
    Operation: &openpit.AccountAdjustmentOperation{
      Balance: &openpit.AccountAdjustmentBalanceOperation{
        Asset: usd,
      },
    },
    Amount: &openpit.AccountAdjustmentAmount{
      Total: &openpit.AdjustmentAmount{
        Kind:  openpit.AdjustmentAmountKindAbsolute,
        Value: totalCash,
      },
    },
  },
  {
    Operation: &openpit.AccountAdjustmentOperation{
      Position: &openpit.AccountAdjustmentPositionOperation{
        Instrument: openpit.Instrument{
          UnderlyingAsset: spx,
          SettlementAsset: usd,
        },
        CollateralAsset:  usd,
        AverageEntryPrice: entryPrice,
        Mode:             param.PositionModeHedged,
      },
    },
    Amount: &openpit.AccountAdjustmentAmount{
      Total: &openpit.AdjustmentAmount{
        Kind:  openpit.AdjustmentAmountKindAbsolute,
        Value: totalPosition,
      },
    },
  },
}

_ = engine.ApplyAccountAdjustment(accountID, adjustments)
```

Python:

```python
# Build one batch that mixes balance and position adjustments.
account_id = openpit.param.AccountId.from_u64(99224416)

adjustments = [
    openpit.AccountAdjustment(
        operation=openpit.AccountAdjustmentBalanceOperation(asset="USD"),
        amount=openpit.AccountAdjustmentAmount(
            total=openpit.param.AdjustmentAmount.absolute(
                openpit.param.PositionSize(10000)
            )
        ),
    ),
    openpit.AccountAdjustment(
        operation=openpit.AccountAdjustmentPositionOperation(
            instrument=openpit.Instrument("SPX", "USD"),
            collateral_asset="USD",
            average_entry_price=openpit.param.Price(95000),
            mode=openpit.param.PositionMode.HEDGED,
        ),
        amount=openpit.AccountAdjustmentAmount(
            total=openpit.param.AdjustmentAmount.absolute(
                openpit.param.PositionSize(-3)
            )
        ),
    ),
]

# The engine validates the whole batch atomically.
engine = openpit.Engine.builder().build()
result = engine.apply_account_adjustment(account_id=account_id, adjustments=adjustments)
assert result.ok
```

Rust:

```rust
use openpit::param::{
    AccountId, AdjustmentAmount, Asset, PositionMode, PositionSize, Price,
};
use openpit::{
    AccountAdjustmentAmount, AccountAdjustmentBalanceOperation,
    AccountAdjustmentPositionOperation, Engine, Instrument,
};

#[derive(Clone)]
enum AccountAdjustmentOperation {
    Balance(AccountAdjustmentBalanceOperation),
    Position(AccountAdjustmentPositionOperation),
}

#[derive(Clone)]
struct AccountAdjustment {
    operation: AccountAdjustmentOperation,
    amount: AccountAdjustmentAmount,
}

// Build one batch that mixes balance and position adjustments.
let account_id = AccountId::from_u64(99224416);

let adjustments = vec![
    AccountAdjustment {
        operation: AccountAdjustmentOperation::Balance(
            AccountAdjustmentBalanceOperation {
                asset: Asset::new("USD")?,
                average_entry_price: None,
            },
        ),
        amount: AccountAdjustmentAmount {
            total: Some(AdjustmentAmount::Absolute(
                PositionSize::from_f64(10000.0)?,
            )),
            reserved: None,
            pending: None,
        },
    },
    AccountAdjustment {
        operation: AccountAdjustmentOperation::Position(
            AccountAdjustmentPositionOperation {
                instrument: Instrument::new(
                    Asset::new("SPX")?,
                    Asset::new("USD")?,
                ),
                collateral_asset: Asset::new("USD")?,
                average_entry_price: Price::from_f64(95000.0)?,
                mode: PositionMode::Hedged,
                leverage: None,
            },
        ),
        amount: AccountAdjustmentAmount {
            total: Some(AdjustmentAmount::Absolute(
                PositionSize::from_f64(-3.0)?,
            )),
            reserved: None,
            pending: None,
        },
    },
];

// The engine validates the whole batch atomically.
let engine = Engine::<(), (), AccountAdjustment>::builder().build()?;
let result = engine.apply_account_adjustment(account_id, &adjustments);
assert!(result.is_ok());
```

## Writing an Account Adjustment Policy with Rollback

Account adjustment policies can register rollback actions that undo
intermediate state if a later element in the batch is rejected. The engine
applies rollback actions in reverse registration order (last registered = first
rolled back).

### Rollback Safety

Account adjustment batches run within a single engine call. No external system
(venue, risk aggregator) observes intermediate state between elements. This
means **rollback by absolute value is safe**: a policy can capture the current
value before modification and restore it on rollback without risking
inconsistency.

This is different from the pre-trade pipeline, where a reservation may be
observed by external systems between creation and finalization. Pre-trade
policies should prefer delta-based rollback.

### Example: Balance Limit Policy

The policy below tracks cumulative adjustment totals per asset and rejects the
batch if any asset exceeds a configured limit. On rejection, all previously
accumulated totals are rolled back to their state before the batch started.

Go:

```go
type CumulativeLimitPolicy struct {
  maxCumulative param.Volume
  totals        map[string]param.Volume
}

func (v *CumulativeLimitPolicy) Name() string { return "CumulativeLimitPolicy" }

func (v *CumulativeLimitPolicy) ApplyAccountAdjustment(
  accountID param.AccountID,
  adjustment openpit.AccountAdjustment,
) (*pretrade.Reject, func(), func()) {
  _ = accountID
  _ = adjustment
  return nil, func() {}, func() {}
}
```

Python:

```python
import openpit


class CumulativeLimitPolicy(openpit.AccountAdjustmentPolicy):
    """Tracks cumulative totals per asset, rejects batch on limit breach."""

    def __init__(self, max_cumulative: openpit.param.Volume) -> None:
        self._max = max_cumulative
        self._totals: dict[str, openpit.param.Volume] = {}

    @property
    def name(self) -> str:
        return "CumulativeLimitPolicy"

    def apply_account_adjustment(
        self,
        ctx: openpit.AccountAdjustmentContext,
        account_id: openpit.param.AccountId,
        adjustment: openpit.AccountAdjustment,
    ) -> (
        openpit.pretrade.PolicyReject
        | tuple[openpit.Mutation, ...]
        | None
    ):
        del ctx, account_id
        # Use the asset as the aggregation key for the cumulative limit.
        asset_id = adjustment.operation.asset

        prev = self._totals.get(asset_id, openpit.param.Volume("0"))
        # Simplified - real code would add delta to prev.
        new_total = prev

        # Reject if limit breached.
        if new_total > self._max:
            return openpit.pretrade.PolicyReject(
                code=openpit.pretrade.RejectCode.RISK_LIMIT_EXCEEDED,
                reason="cumulative limit exceeded",
                details=f"{asset_id}: {new_total} > {self._max}",
                scope=openpit.pretrade.RejectScope.ACCOUNT,
            )

        # Apply immediately so later adjustments in the same batch
        # see the updated total.
        self._totals[asset_id] = new_total

        # Rollback by absolute value - safe in account adjustment pipeline
        # because no external system sees intermediate batch state.
        prev_value = prev
        asset_key = asset_id
        return (
            openpit.Mutation(
                commit=lambda: None,  # Commit is empty: state was applied eagerly.
                rollback=lambda: self._totals.__setitem__(asset_key, prev_value),
            ),
        )
```

Rust:

```rust
use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use openpit::{AccountAdjustmentContext, AccountAdjustmentPolicy, Mutation};
use openpit::param::{AccountId, Volume};
use openpit::pretrade::{Reject, RejectCode, RejectScope};

struct BalanceLimitPolicy {
    max_total: Volume,
    totals: Rc<RefCell<HashMap<String, Volume>>>,
}

impl BalanceLimitPolicy {
    fn new(max_total: Volume) -> Self {
        Self {
            max_total,
            totals: Rc::new(RefCell::new(HashMap::new())),
        }
    }
}

/// Adjustment type must expose an asset and a delta amount.
trait HasAssetDelta {
    fn asset_id(&self) -> &str;
    fn delta(&self) -> Volume;
}

impl<A: HasAssetDelta> AccountAdjustmentPolicy<A> for BalanceLimitPolicy {
    fn name(&self) -> &str {
        "BalanceLimitPolicy"
    }

    fn apply_account_adjustment(
        &self,
        _ctx: &AccountAdjustmentContext,
        _account_id: AccountId,
        adjustment: &A,
        mutations: &mut Mutations,
    ) -> Result<(), Reject> {
        // Use the asset as the aggregation key for the cumulative limit.
        let asset_id = adjustment.asset_id().to_owned();
        let delta = adjustment.delta();

        let prev_total = {
            let totals = self.totals.borrow();
            totals
                .get(&asset_id)
                .copied()
                .unwrap_or(Volume::from_str("0").unwrap())
        };

        let new_total = prev_total; // simplified: prev_total + delta

        if new_total > self.max_total {
            return Err(Reject::new(
                <Self as AccountAdjustmentPolicy<A>>::name(self),
                RejectScope::Account,
                RejectCode::RiskLimitExceeded,
                "cumulative adjustment exceeds limit",
                format!("asset {asset_id}: {new_total} > {}", self.max_total),
            ));
        }

        // Apply immediately so later adjustments in the same batch
        // see the updated total.
        self.totals
            .borrow_mut()
            .insert(asset_id.clone(), new_total);

        // Register rollback: restore previous absolute value.
        // Safe because account adjustment batches are fully internal.
        let rollback_totals = Rc::clone(&self.totals);
        let commit_totals = Rc::clone(&self.totals);
        let rollback_asset = asset_id.clone();
        let commit_asset = asset_id;
        let _ = delta;

        mutations.push(Mutation::new(
            move || {
                // Commit is empty: state was applied eagerly.
                let _ = commit_totals;
                let _ = commit_asset;
            },
            move || {
                // Rollback: restore absolute value captured before modification.
                rollback_totals
                    .borrow_mut()
                    .insert(rollback_asset, prev_total);
            },
        ));

        Ok(())
    }
}
```
