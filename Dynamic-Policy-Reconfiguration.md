<!-- markdownlint-disable MD010 MD013 MD033 -->
# Dynamic Policy Reconfiguration

**Retune a policy while the engine is running, without rebuilding it.**

The engine owns synchronization. Ordinary setting lookups stay on the hot path,
but a Spot Funds P&L barrier retune or account-group membership change is a rare
global transition: concurrent account-state operations can wait across all
accounts until it completes.

A settings retune never resets live counters or accumulated state. A rate-limit
barrier key, including its mode, that survives a replacement keeps counting
in the same window.
Rate-limit, order-size, and Spot Funds pricing, slippage, limit-mode, or
position-limit changes apply from the next order onward. Spot Funds P&L barrier
retunes are immediate: the same call sweeps the affected known accounts.
For a `Reject`-mode instance, a halted account under any barrier mode or an
account beyond a `Reject` barrier is blocked before configuration returns.
For a review-mode instance, only blocks with an evaluation-failure code take
effect; halted-P&L blocks are dropped. A review barrier's numeric breach
records no block or review mark during configuration.
Force-setting a P&L accumulator is immediate too; it is the explicit call
covered in [Force-set Accumulated P&L](#force-set-accumulated-pl) below.

## How It Works

A built-in policy holds its runtime-tunable configuration in a settings cell.
Registering a built-in through the normal builder path captures that cell
under the policy instance name. Updating through the engine and reading
from the instance touch one shared value: a published update is visible to
the running instance on its next check.

## The Retune API

Obtain the configurator from the engine and call the typed method for the policy
you want to retune:

- **Go**: `engine.Configure().RateLimit(name, brokers, assets, accounts,
  accountAssets)`.
- **Python**: `engine.configure().rate_limit(name, broker_barriers=...)`.
- **JavaScript**: `engine.configure().rateLimit(name, { brokerBarriers: ... })`.
- **C++**: `engine.Configure().RateLimit(name, brokers, assets, accounts,
  accountAssets)`.
- **Rust**: `engine.configure().rate_limit(name, |settings| ...)`.

The same surface exposes `pnl bounds killswitch`, `order size limit`,
`spot funds`, and `review rule` for the other built-ins.

The rate-limit broker axis uses a patch list across every mode: not supplied
leaves it unchanged, a supplied list replaces it, and an empty list clears it.
Each barrier's mode is part of its key; the list accepts at most one broker
barrier per mode.

- **Go**: the single `RateLimit(name, brokers, assets, accounts, accountAssets)`
  method takes slices. `nil` leaves an axis unchanged, an empty non-nil slice
  clears it, and a nonempty slice replaces it across every mode.
- **Python**: omit `broker_barriers` or pass `None` to leave it unchanged;
  `broker_barriers=[]` clears it.
- **JavaScript**: omit `brokerBarriers` or pass `null` to leave it unchanged;
  `brokerBarriers: []` clears it.
- **C++**: pass `std::optional<std::vector<RateLimitBrokerBarrier>>`;
  `std::nullopt` leaves it unchanged, an engaged empty vector clears it.
- **Rust**: omit the setter to leave it unchanged; call
  `settings.set_broker_barriers(barriers)` to replace it, or pass an empty
  iterable to clear it.

Order-size broker barriers use a separate singular update:

- **Go**: use `OrderSizeLimitUpdate` when the broker axis itself changes.
  `optional.None` leaves it unchanged,
  `optional.Some[*policies.OrderSizeBrokerBarrier](nil)` clears it, and
  `optional.Some(&barrier)` replaces it.
- **Python**: `broker=None` leaves the broker barrier unchanged; pass
  `clear_broker=True` to remove it. `broker` and `clear_broker=True` cannot be
  provided together.
- **JavaScript**: omit `broker` to leave it unchanged; pass
  `clearBroker: true` to remove it. `broker` and `clearBroker: true` cannot be
  provided together.
- **C++**: use `OrderSizeBrokerBarrierUpdate::Unchanged()`, `Clear()`, or
  `Set(barrier)` for order size. Vector axes use
  `std::nullopt` for unchanged and an engaged empty vector for clear.
- **Rust**: call `settings.set_broker(None)` inside the configure closure.

The review rule updates each level - account, account group, and global - on
its own. A level that is not supplied stays as it is, a list replaces it, and
an empty list clears it; the global rule is set or cleared.

- **Go**: `ReviewRule(name, global, groups, accounts)` takes the global rule as
  an `optional.Option`: `optional.None` keeps it,
  `optional.Some[*policies.ReviewRuleGlobalRule](nil)` clears it, and
  `optional.Some(&rule)` sets it. A `nil` slice keeps a level and an empty
  non-nil slice clears it.
- **Python**: omit an argument or pass `None` to keep a level; an empty list
  clears it. `clear_global_rule=True` removes the global rule, and it cannot be
  combined with `global_rule`.
- **JavaScript**: omit an option or pass `null` to keep a level; an empty array
  clears it. `clearGlobalRule: true` removes the global rule, and it cannot be
  combined with `globalRule`.
- **C++**: pass `ReviewRuleGlobalRuleUpdate::Unchanged()`, `Clear()`, or
  `Set(instruments)` for the global rule; `std::nullopt` keeps a level and an
  engaged empty vector clears it.
- **Rust**: call `settings.set_global(None)` to clear the global rule, and
  `settings.set_account_group_rules(rules)` or `settings.set_account_rules(rules)`
  with an empty iterable to clear a level.

See [Review Rules](Review-Rules#examples) for a complete example.

The C++ Spot Funds global P&L tier takes
`std::optional<std::vector<SpotFundsPnlBoundsBarrier>>`: `std::nullopt` leaves
it unchanged, a supplied vector replaces every mode, and an engaged empty
vector clears it. All Spot Funds P&L tiers use this list PATCH contract; see
[Spot Funds runtime reconfiguration](Spot-Funds#runtime-reconfiguration) for
each binding's spelling.

For the standalone P&L bounds kill switch, `initial pnl` is mandatory when an
account+asset barrier is constructed because it seeds P&L accumulated before
engine startup. Runtime barrier replacement has no `initial pnl` and uses the
current live accumulator on the next policy check. A duplicate `(settlement
asset, mode)` on the broker axis or `(account, settlement asset, mode)` on the
account axis fails the entire retune and leaves the previous barriers in force
on both axes.

In the default `Reject` instance mode, Spot Funds follows the runtime contract
below. Its barriers carry a mandatory currency, a rule mode, and at least one
bound, and never seed account state. Each mode resolves independently through
the tier cascade. For an account
with a known effective currency, a mismatching account-specific barrier blocks
the account. Mismatching account-group and global barriers are skipped; if no
fallback matches and there is no account barrier, the account has no control.
Without an effective currency, no level is filtered by currency and the first
in-scope barrier is effective. Bounds are plain
numbers in the barrier's own currency and are never FX-converted. The same
configuration call bounds its
candidate sweep by the barrier tiers that changed. A global change sweeps
accounts known through the Spot Funds P&L ledger, holdings, explicit account
barriers, registered account-group membership, or explicit account currency.
An active in-flight holdings mutation also keeps its account in the holdings
candidate set after the provisional row is physically pruned while rollback
can still restore it. Finalized pruned history is excluded; this is not a
historical seen registry.
An account/group-only change sweeps the changed account targets and members of
the changed groups. Every candidate is then resolved through the cascade with
its own effective currency. A retune that changes only a barrier's currency is
an ordinary effective-barrier change. An account-specific mismatch blocks its
account; group/global barriers evaluate accounts they newly match, while
accounts they no longer match lose that fallback control without being
unblocked. Accounts without an effective currency still select the first
in-scope barrier and are evaluated when that barrier changes. An unset ledger is
evaluated as implicit zero without
storing or publishing an outcome. An entirely unseen future account is checked
on its first policy access. A candidate already halted under any effective
barrier, or out of bounds under a `Reject` barrier, gets an individual block
before the call returns. A review barrier's numeric breach records no block.
The retune result contains
per-account outcomes - an account plus its block - only for blocks newly
recorded by that call. It is not the current set of blocked accounts: an
account already blocked for an earlier cause is absent because the Engine
preserves its first cause. To set the live accumulator deliberately - instead
of retuning the bounds around it - use the explicit call described in
[Spot Funds runtime reconfiguration](Spot-Funds#runtime-reconfiguration).

Spot Funds retunes, account-group membership, retirement and all currency
setters and clearers are caller-guaranteed exclusive operations in every mode,
including full sync. No other engine call may be in flight, including custom
callbacks. Debug builds detect overlap; release builds have no transition
coordinator, lock or wait. The existing async `Exclusive` protocol provides
this boundary in Go and C++.

**Warning:** direct currency writes on an account or account group are
unchecked and re-evaluate nothing. Stored PnL and cost basis accumulated under
a different effective currency lose their meaning; the SDK guarantees nothing
about them and does not convert, detect, or report the change. Barrier
selection itself stays deterministic: new operations resolve the new effective
currency, while in-flight operations keep resolved values. An existing block is neither
released nor re-recorded. Account-group membership changes remain the
exception: they resolve the effective currency on each side of the transition
and re-evaluate realized bounds when the effective realized barrier changes or
an unchanged realized account barrier flips currency-match status. An otherwise
unchanged group or global barrier does not trigger another evaluation. See the
[axis group-change behavior](Spot-Funds#unrealized-and-total-pnl-bounds).

Spot Funds P&L bounds are optional. A plain Spot Funds policy starts with no
barriers and can receive its first barrier through the runtime configurator.
Every barrier carries a currency, so a policy can hold group or global barriers
that no current account matches; those are configuration without control until
an account resolves to that currency. An account barrier remains control for its
named account: a known-currency mismatch blocks rather than becoming inactive.
The global tier is a list with at most one barrier per rule mode, independently
for each PnL axis. Account-group and account keys likewise include the mode;
currency is an attribute, not a key. All tiers use PATCH lists: an omitted or
null-like list is unchanged, a supplied list replaces the tier wholesale across
all modes, and an empty list clears it. A repeated key and mode in any list
fails the entire call before anything applies. Rust reports
`DuplicatePnlGlobalBarrier`, `DuplicatePnlAccountGroupBarrier`, or
`DuplicatePnlAccountBarrier` through `SpotFundsConfigError`; bindings report
their configuration validation error. Clearing all three tiers disables only
realized-bound checks and their fail-closed account blocking. Account and
position PnL calculation, state, and publication continue. Only the dedicated
construction-time Spot Funds P&L builder requires at least one barrier. Clearing
a barrier returns no block for an account when the call records no new
individual block - for example because no fallback becomes effective, the state
is inside that fallback, or the account already has a stored block. A newly
exposed fallback is evaluated for candidates selected by the changed tiers in
the same call. Clearing never releases an existing engine-level account block.

### Policy Names

The `name` selects which registered instance to retune. It defaults to the
policy name shown below. Give two instances of the same policy distinct names
at registration, then pass the intended instance's name to each configure
call. See [Review Mode](Review-Mode#rule-modes) for the registration options.

| Policy                      | Name                          |
|-----------------------------|-------------------------------|
| Rate limit                  | `RateLimitPolicy`             |
| Order-size limit            | `OrderSizeLimitPolicy`        |
| P&L bounds kill-switch      | `PnlBoundsKillSwitchPolicy`   |
| Spot funds                  | `SpotFundsPolicy`             |
| Review rule                 | `ReviewRulePolicy`            |

### Error Handling

A retune fails without touching the live settings in three cases: the name is
unknown, the named policy has a different settings type than the call targets,
or the new values fail validation. Each binding reports those three kinds
through its idiomatic error surface:

- Go: `*configure.Error` and `configure.ErrorKind`.
- Python: `PolicyConfigureError` and `ConfigureErrorKind`.
- JS: `PolicyConfigureError` and `ConfigureErrorKind`.
- C++: `openpit::ConfigureError` and `openpit::ConfigureErrorKind`.
- Rust: `ConfigureError`.

In JavaScript, an options object that carries an own enumerable string key the
method does not know, including in a nested entry, throws `TypeError` naming the
key before anything is applied, so the live settings stay unchanged. Symbol,
inherited and non-enumerable properties are not checked for unknown keys; known
fields are read as usual. This is not one of the three configure error kinds.

For rate limit, a repeated (target, mode) pair in any input list is a validation
error. The entire configure call fails without changing any live settings.

For review rule, a repeated account or account-group key in a level, an empty
exact instrument list, and a repeated instrument inside a list are validation
errors. A rule placed at the wrong level, or a global rule set together with
the clear flag, is refused as a shape error before the policy is touched: a
`ValueError` in Python and a `ParamError` in JavaScript. See
[Review Rules](Review-Rules#errors).

Configuring the same engine again from inside a configuration closure breaks
the [callback contract](Policy-API#calling-back-into-the-engine-from-a-callback):
debug builds panic, release builds do not check.

## Retune a Built-in Policy

The example below registers a rate-limit policy with a generous broker limit,
admits three orders, then tightens the limit at runtime. The next order is
rejected against the new limit, proving the live policy reads the retuned value.

`order` is the AAPL/USD order built in [Getting Started](Getting-Started).

<details><summary>Go</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_wiki_test.go -->
```go
// Register the rate-limit policy through Builtin so the engine keeps a
// handle to its settings; built-in policies are configurable by name.
engine, err := openpit.NewEngineBuilder().
	FullSync().
	Builtin(
		policies.BuildRateLimit().BrokerBarriers(
			policies.RateLimitBrokerBarrier{
				Mode: reject.RuleModeReject,
				Limit: policies.RateLimit{
					MaxOrders: 5,
					Window:    60 * time.Second,
				},
			},
		),
	).
	Build()
if err != nil {
	return err
}
defer engine.Stop()

// The generous limit of 5 admits the first three orders.
for i := 0; i < 3; i++ {
	reservation, rejects, err := engine.ExecutePreTrade(order)
	if err != nil {
		return err
	}
	if rejects != nil {
		return fmt.Errorf("unexpected rejects: %v", rejects)
	}
	reservation.CommitAndClose()
}

// Tighten the broker limit to 2 at runtime, without rebuilding the engine.
// Built-in policies register under their type name
// (policies.RateLimitPolicyName).
err = engine.Configure().RateLimit(
	policies.RateLimitPolicyName,
	[]policies.RateLimitBrokerBarrier{{
		Mode:  reject.RuleModeReject,
		Limit: policies.RateLimit{MaxOrders: 2, Window: 60 * time.Second},
	}},
	nil,
	nil,
	nil,
)
if err != nil {
	return err
}

// The next order would have passed under the old limit of 5; the new limit
// of 2 rejects it, proving the live policy reads the retuned value.
unexpected, rejects, err := engine.ExecutePreTrade(order)
if err != nil {
	return err
}
if unexpected != nil {
	unexpected.Close()
}
if len(rejects) != 1 || rejects[0].Reason != "rate limit exceeded: broker barrier" {
	return fmt.Errorf("unexpected rejects: %v", rejects)
}
fmt.Println(rejects[0].Reason) // "rate limit exceeded: broker barrier"
```

</details>

<details><summary>Python</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_wiki.py -->
```python
import datetime

import openpit
import openpit.pretrade.policies

# Register the rate-limit policy through builtin so the engine keeps a
# handle to its settings; built-in policies are configurable by name.
engine = (
    openpit.Engine.builder()
    .no_sync()
    .builtin(
        openpit.pretrade.policies.build_rate_limit().broker_barriers(
            openpit.pretrade.policies.RateLimitBrokerBarrier(
                limit=openpit.pretrade.policies.RateLimit(
                    max_orders=5,
                    window=datetime.timedelta(seconds=60),
                ),
            ),
        )
    )
    .build()
)

# The generous limit of 5 admits the first three orders.
for _ in range(3):
    execute_result = engine.execute_pre_trade(order=order)
    assert execute_result.ok
    execute_result.reservation.commit()

# Tighten the broker limit to 2 at runtime, without rebuilding the engine.
# Built-in policies register under their type name (RateLimitBuilder.NAME).
engine.configure().rate_limit(
    openpit.pretrade.policies.RateLimitBuilder.NAME,
    broker_barriers=[
        openpit.pretrade.policies.RateLimitBrokerBarrier(
            limit=openpit.pretrade.policies.RateLimit(
                max_orders=2,
                window=datetime.timedelta(seconds=60),
            ),
        ),
    ],
)

# The next order would have passed under the old limit of 5; the new limit
# of 2 rejects it, proving the live policy reads the retuned value.
execute_result = engine.execute_pre_trade(order=order)
assert not execute_result.ok
assert execute_result.rejects[0].reason == "rate limit exceeded: broker barrier"
```

</details>

<details><summary>JavaScript</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/configure.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { TradeAmount } from "@openpit/engine/param";
import { type OrderInit } from "@openpit/engine/model";
import {
  buildRateLimit,
  RateLimit,
  RateLimitBrokerBarrier,
  RateLimitBuilder,
} from "@openpit/engine/pretrade/policies";

const order = (): OrderInit => ({
  operation: {
    underlyingAsset: "AAPL",
    settlementAsset: "USD",
    accountId: 99_224_416n,
    side: "BUY",
    tradeAmount: TradeAmount.quantity("1"),
    price: "100",
  },
});

// Register the rate-limit policy through builtin so the engine keeps a
// handle to its settings; built-in policies are configurable by name.
const engine = Engine.builder()
  .builtin(
    buildRateLimit().brokerBarriers([
      new RateLimitBrokerBarrier(new RateLimit(5, 60_000)),
    ]),
  )
  .build();

// The generous limit of 5 admits the first three orders.
for (let i = 0; i < 3; i += 1) {
  const result = engine.executePreTrade(order());
  if (!result.ok) {
    throw new Error("unexpected rejects");
  }
  const reservation = result.reservation;
  if (reservation === undefined) {
    throw new Error("accepted execute result is missing its reservation");
  }
  reservation.commit();
}

// Tighten the broker limit to 2 at runtime, without rebuilding the engine.
// Built-in policies register under their type name (RateLimitBuilder.NAME).
engine.configure().rateLimit(RateLimitBuilder.NAME, {
  brokerBarriers: [new RateLimitBrokerBarrier(new RateLimit(2, 60_000))],
});

// The next order would have passed under the old limit of 5; the new limit
// of 2 rejects it, proving the live policy reads the retuned value.
const rejected = engine.executePreTrade(order());
console.log(rejected.rejects[0]!.reason); // "rate limit exceeded: broker barrier"
```

</details>

<details><summary>C++</summary>

Include `<stdexcept>` for the error checks.

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/dynamic_policy_reconfiguration_test.cpp -->
```cpp
namespace policies = openpit::pretrade::policies;

// Register the rate-limit policy through the builder so the engine keeps a
// handle to its settings; built-in policies are configurable by name.
openpit::EngineBuilder builder(openpit::SyncPolicy::None);
builder.Add(
    policies::RateLimitPolicy{}.BrokerBarrier(policies::RateLimitBrokerBarrier(
        policies::RateLimit(/*maxOrders=*/5,
                            /*windowNanoseconds=*/60'000'000'000))));
openpit::Engine engine = builder.Build();

// The generous limit of 5 admits the first three orders.
for (int i = 0; i < 3; ++i) {
  openpit::pretrade::ExecuteResult result = engine.ExecutePreTrade(order);
  if (!result.Passed()) {
    throw std::runtime_error("unexpected order rejection");
  }
  result.reservation->Commit();
}

// Tighten the broker limit to 2 at runtime, without rebuilding the engine.
// Built-in policies register under their type name (RateLimitPolicyName).
engine.Configure().RateLimit(
    policies::RateLimitPolicyName,
    std::vector{
        policies::RateLimitBrokerBarrier(policies::RateLimit(
            /*maxOrders=*/2,
            /*windowNanoseconds=*/60'000'000'000))});

// The next order would have passed under the old limit of 5; the new limit
// of 2 rejects it, proving the live policy reads the retuned value.
const openpit::pretrade::ExecuteResult rejected =
    engine.ExecutePreTrade(order);
if (rejected.Passed() || rejected.rejects.size() != 1) {
  throw std::logic_error("expected a single rejection");
}
std::cout << rejected.rejects.front().reason << "\n";
```

</details>

<details><summary>Rust</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_wiki.rs -->
```rust
use std::time::Duration;

use openpit::pretrade::policies::{
    RateLimit,
    RateLimitBrokerBarrier,
    RateLimitPolicy,
    RateLimitPolicyError,
    RateLimitSettings,
};
use openpit::storage::NoLocking;
use openpit::{Engine, OrderOperation, WithExecutionReportOperation, WithFinancialImpact};

type Report = WithExecutionReportOperation<WithFinancialImpact<()>>;

// Register the rate-limit policy so the engine keeps a handle to its
// settings cell; built-in policies are configurable by name.
let builder = Engine::builder::<OrderOperation, Report, ()>().no_sync();
let policy = RateLimitPolicy::new(
    RateLimitSettings::new(
        [RateLimitBrokerBarrier {
            mode: openpit::pretrade::RuleMode::Reject,
            limit: RateLimit {
                max_orders: 5,
                window: Duration::from_secs(60),
            },
        }],
        [],
        [],
        [],
    )?,
    builder.storage_builder(),
);
let engine = builder.pre_trade(policy).build()?;

// The generous limit of 5 admits the first three orders. `order` is the
// AAPL/USD order built in Getting Started.
for _ in 0..3 {
    engine.execute_pre_trade(order.clone())?.commit();
}

// Tighten the broker limit to 2 at runtime, without rebuilding the engine.
// Built-in policies register under their own name (RateLimitPolicy::NAME).
let name = RateLimitPolicy::<NoLocking>::NAME;
engine
    .configure()
    .rate_limit::<RateLimitPolicyError>(name, |settings| {
        settings.set_broker_barriers([RateLimitBrokerBarrier {
            mode: openpit::pretrade::RuleMode::Reject,
            limit: RateLimit {
                max_orders: 2,
                window: Duration::from_secs(60),
            },
        }])
    })?;

// The next order would have passed under the old limit of 5; the new limit
// of 2 rejects it, proving the live policy reads the retuned value.
let rejects = engine.execute_pre_trade(order)
    .err()
    .expect("order beyond the tightened limit must be rejected");
assert_eq!(rejects[0].reason, "rate limit exceeded: broker barrier");
```

</details>

## Force-set Accumulated P&L

A bounds retune never moves booked P&L: it changes the thresholds and re-reads
the engine's current live accumulator. Sometimes you need the opposite - to
seed or correct the live accumulator itself, for example to reconcile against an
external ledger of record after a restart or a manual position transfer.

Force-setting the P&L is an absolute assignment (upsert) of the live accumulated
P&L for one `(account, settlement asset)` entry. It creates the entry if absent,
exactly as a construction-time seed would, and the new value is evaluated against
the live bounds on the next order.

If the forced value breaches a `Reject` bound, a policy in the default `Reject`
[instance mode](Review-Mode#rule-modes) rejects the next order and latches an
account block. For that breach, a review-mode registration gives the next
unconfirmed order a mark of its mode. A review bound breach gives the next
unconfirmed order a mark of the barrier's mode. Neither mark blocks the account.
See [Review Mode](Review-Mode). Force-setting the accumulator never clears an
existing block.

The example below registers a kill-switch policy with a `Reject` broker barrier
whose lower bound is -100 USD, admits an order while the account's P&L is 0, then
force-sets the account's accumulated P&L to -150 USD. The next order for that
account is rejected against the breached lower bound.

`order` is the AAPL/USD order built in [Getting Started](Getting-Started).

<details><summary>Go</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_wiki_test.go -->
```go
account := param.NewAccountIDFromUint64(99224416)
usd, err := param.NewAsset("USD")
if err != nil {
	return err
}
lowerBound, err := param.NewPnlFromString("-100")
if err != nil {
	return err
}

// Register the kill-switch policy through Builtin so the engine keeps a
// handle to its accumulator; built-in policies are configurable by name.
engine, err := openpit.NewEngineBuilder().
	FullSync().
	Builtin(
		policies.BuildPnlBoundsKillSwitch().BrokerBarriers(
			policies.PnlBoundsBrokerBarrier{
				SettlementAsset: usd,
				LowerBound:      optional.Some(lowerBound),
			},
		),
	).
	Build()
if err != nil {
	return err
}
defer engine.Stop()

// With no P&L history the order passes against the lower bound of -100.
reservation, rejects, err := engine.ExecutePreTrade(order)
if err != nil {
	return err
}
if rejects != nil {
	return fmt.Errorf("unexpected rejects: %v", rejects)
}
reservation.CommitAndClose()

// Force-set the account's accumulated P&L to -150 USD, below the bound.
// Built-in policies register under their type name
// (policies.PnlBoundsKillSwitchPolicyName).
forced, err := param.NewPnlFromString("-150")
if err != nil {
	return err
}
err = engine.Configure().SetAccountPnl(
	policies.PnlBoundsKillSwitchPolicyName,
	account,
	usd,
	forced,
)
if err != nil {
	return err
}

// The next order for that account breaches the lower bound and is rejected;
// the breach also latches an engine-level block on the account.
unexpected, rejects, err := engine.ExecutePreTrade(order)
if err != nil {
	return err
}
if unexpected != nil {
	unexpected.Close()
}
if len(rejects) != 1 || rejects[0].Reason != "pnl kill switch triggered: broker barrier" {
	return fmt.Errorf("unexpected rejects: %v", rejects)
}
fmt.Println(rejects[0].Reason) // "pnl kill switch triggered: broker barrier"
```

</details>

<details><summary>Python</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_wiki.py -->
```python
import openpit
import openpit.pretrade.policies

account = openpit.param.AccountId.from_int(99224416)

# Register the kill-switch policy through builtin so the engine keeps a
# handle to its accumulator; built-in policies are configurable by name.
engine = (
    openpit.Engine.builder()
    .no_sync()
    .builtin(
        openpit.pretrade.policies.build_pnl_bounds_killswitch().broker_barriers(
            openpit.pretrade.policies.PnlBoundsBrokerBarrier(
                settlement_asset=openpit.param.Asset("USD"),
                lower_bound=openpit.param.Pnl(-100),
            ),
        )
    )
    .build()
)

# With no P&L history the order passes against the lower bound of -100.
execute_result = engine.execute_pre_trade(order=order)
assert execute_result.ok
execute_result.reservation.commit()

# Force-set the account's accumulated P&L to -150 USD, below the bound.
# Built-in policies register under their type name (PnlBoundsKillswitchBuilder.NAME).
engine.configure().set_account_pnl(
    openpit.pretrade.policies.PnlBoundsKillswitchBuilder.NAME,
    account=account,
    settlement_asset=openpit.param.Asset("USD"),
    pnl=openpit.param.Pnl(-150),
)

# The next order for that account breaches the lower bound and is rejected;
# the breach also latches an engine-level block on the account.
execute_result = engine.execute_pre_trade(order=order)
assert not execute_result.ok
assert execute_result.rejects[0].reason == "pnl kill switch triggered: broker barrier"
```

</details>

<details><summary>JavaScript</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/configure.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { TradeAmount } from "@openpit/engine/param";
import { type OrderInit } from "@openpit/engine/model";
import {
  buildPnlBoundsKillswitch,
  PnlBoundsBrokerBarrier,
  PnlBoundsKillswitchBuilder,
} from "@openpit/engine/pretrade/policies";

const accountId = 99_224_416n;
const order = (): OrderInit => ({
  operation: {
    underlyingAsset: "AAPL",
    settlementAsset: "USD",
    accountId,
    side: "BUY",
    tradeAmount: TradeAmount.quantity("1"),
    price: "100",
  },
});

// Register the kill-switch policy through builtin so the engine keeps a
// handle to its accumulator; built-in policies are configurable by name.
const engine = Engine.builder()
  .builtin(
    buildPnlBoundsKillswitch().brokerBarriers([
      new PnlBoundsBrokerBarrier("USD", "-100", undefined),
    ]),
  )
  .build();

// With no P&L history the order passes against the lower bound of -100.
const first = engine.executePreTrade(order());
if (!first.ok) {
  throw new Error("unexpected rejects");
}
const firstReservation = first.reservation;
if (firstReservation === undefined) {
  throw new Error("accepted execute result is missing its reservation");
}
firstReservation.commit();

// Force-set the account's accumulated P&L to -150 USD, below the bound.
// Built-in policies register under their type name
// (PnlBoundsKillswitchBuilder.NAME).
engine.configure().setAccountPnl(PnlBoundsKillswitchBuilder.NAME, {
  account: accountId,
  settlementAsset: "USD",
  pnl: "-150",
});

// The next order for that account breaches the lower bound and is rejected;
// the breach also latches an engine-level block on the account.
const rejected = engine.startPreTrade(order());
console.log(rejected.rejects[0]!.reason); // "pnl kill switch triggered: broker barrier"
```

</details>

<details><summary>C++</summary>

Include `<stdexcept>` for the error checks.

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/dynamic_policy_reconfiguration_test.cpp -->
```cpp
namespace policies = openpit::pretrade::policies;

const openpit::param::AccountId account =
    openpit::param::AccountId::FromUint64(99224416);

// Register the kill-switch policy through the builder so the engine keeps a
// handle to its accumulator; built-in policies are configurable by name.
openpit::EngineBuilder builder(openpit::SyncPolicy::None);
policies::PnlBoundsBrokerBarrier barrier{openpit::param::Asset("USD")};
barrier.lowerBound = openpit::param::Pnl::FromString("-100");
builder.Add(policies::PnlBoundsKillSwitchPolicy{}.BrokerBarrier(barrier));
openpit::Engine engine = builder.Build();

// With no P&L history the order passes against the lower bound of -100.
openpit::pretrade::ExecuteResult first = engine.ExecutePreTrade(order);
if (!first.Passed()) {
  throw std::runtime_error("unexpected order rejection");
}
first.reservation->Commit();

// Force-set the account's accumulated P&L to -150 USD, below the bound.
// Built-in policies register under their type name
// (PnlBoundsKillSwitchPolicyName).
engine.Configure().SetAccountPnl(
    policies::PnlBoundsKillSwitchPolicyName, account,
    openpit::param::Asset("USD"),
    openpit::param::Pnl::FromString("-150"));

// The next order for that account breaches the lower bound and is rejected;
// the breach also latches an engine-level block on the account.
const openpit::pretrade::ExecuteResult rejected =
    engine.ExecutePreTrade(order);
if (rejected.Passed() || rejected.rejects.size() != 1) {
  throw std::logic_error("expected a single rejection");
}
std::cout << rejected.rejects.front().reason << "\n";
```

</details>

<details><summary>Rust</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_wiki.rs -->
```rust
use openpit::param::{Asset, Pnl};
use openpit::pretrade::policies::{
    PnlBoundsBrokerBarrier,
    PnlBoundsKillSwitchPolicy,
    PnlBoundsKillSwitchSettings,
};
use openpit::storage::NoLocking;
use openpit::{Engine, OrderOperation, WithExecutionReportOperation, WithFinancialImpact};

type Report = WithExecutionReportOperation<WithFinancialImpact<()>>;

// Register the kill-switch policy so the engine keeps a handle to its
// accumulator; built-in policies are configurable by name.
let builder = Engine::builder::<OrderOperation, Report, ()>().no_sync();
let policy = PnlBoundsKillSwitchPolicy::new(
    PnlBoundsKillSwitchSettings::new(
        [PnlBoundsBrokerBarrier {
            mode: openpit::pretrade::RuleMode::Reject,
            settlement_asset: Asset::new("USD")?,
            lower_bound: Some(Pnl::from_str("-100")?),
            upper_bound: None,
        }],
        [],
    )?,
    builder.storage_builder(),
);
let engine = builder.pre_trade(policy).build()?;

// With no P&L history the order passes against the lower bound of -100.
// `order` is the AAPL/USD order built in Getting Started.
let account = order.account_id;
engine.execute_pre_trade(order.clone())?.commit();

// Force-set the account's accumulated P&L to -150 USD, below the bound.
// Built-in policies register under their own name
// (PnlBoundsKillSwitchPolicy::NAME).
let name = PnlBoundsKillSwitchPolicy::<NoLocking>::NAME;
engine
    .configure()
    .set_account_pnl(name, account, Asset::new("USD")?, Pnl::from_str("-150")?)?;

// The next order for that account breaches the lower bound and is rejected;
// the breach also latches an engine-level block on the account.
let rejects = engine.execute_pre_trade(order)
    .err()
    .expect("order beyond the breached bound must be rejected");
assert_eq!(rejects[0].reason, "pnl kill switch triggered: broker barrier");
```

</details>

## Spot Funds: Global Limit Mode

The global limit mode is the base tier of the three-tier enforcement cascade
described in [Spot Funds - Funds Limit Mode](Spot-Funds#funds-limit-mode).
Each tier accepts Enforce, TrackOnly, ReviewWithHold, or ReviewWithoutHold.
Switching it at runtime takes effect on the next pre-trade check with no engine
rebuild.

The example below seeds 1 000 USD - not enough for a 10-unit AAPL buy at 200
(notional 2 000). In the default Enforce mode the order is rejected. Switching
to TrackOnly lets the same order through and records the reservation against
the deficit. Switching back to Enforce rejects again.

<details><summary>Go</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_wiki_test.go -->
```go
engine, err := openpit.NewEngineBuilder().
	FullSync().
	Builtin(policies.BuildSpotFunds()).
	Build()
if err != nil {
	return err
}
defer engine.Stop()

accountID := param.NewAccountIDFromUint64(99224416)
// Seed 1 000 USD - not enough for 10 AAPL @ 200 (= 2 000 notional).
usd, _ := param.NewAsset("USD")
total, _ := param.NewPositionSizeFromString("1000")
seed, err := model.NewAccountAdjustmentFromValues(model.AccountAdjustmentValues{
	BalanceOperation: optional.Some(
		model.NewAccountAdjustmentBalanceOperationFromValues(
			model.AccountAdjustmentBalanceOperationValues{Asset: optional.Some(usd)},
		),
	),
	Amount: optional.Some(
		model.NewAccountAdjustmentAmountFromValues(model.AccountAdjustmentAmountValues{
			Balance: optional.Some(param.NewAbsoluteAdjustmentAmount(total)),
		}),
	),
})
if err != nil {
	return err
}
seedResult, err := engine.ApplyAccountAdjustment(
	accountID, []model.AccountAdjustment{seed},
)
if err != nil {
	return err
}
if seedResult.BatchError.IsSet() {
	return fmt.Errorf("adjustment rejected: %v", seedResult.BatchError)
}

aapl, _ := param.NewAsset("AAPL")
price, _ := param.NewPriceFromString("200")
qty, _ := param.NewQuantityFromString("10")
order := model.NewOrder()
op := order.EnsureOperationView()
op.SetInstrument(param.NewInstrument(aapl, usd))
op.SetAccountID(accountID)
op.SetSide(param.SideBuy)
op.SetTradeAmount(param.NewQuantityTradeAmount(qty))
op.SetPrice(price)

// Default Enforce: 2 000 notional exceeds 1 000 available - rejected.
unexpected, rejects, err := engine.ExecutePreTrade(order)
if err != nil {
	return err
}
if unexpected != nil {
	unexpected.Close()
}
if len(rejects) != 1 || rejects[0].Reason != "spot funds insufficient" {
	return fmt.Errorf("unexpected rejects: %v", rejects)
}
fmt.Println(rejects[0].Reason) // "spot funds insufficient"

// Switch to TrackOnly: the same order now passes and reserves against deficit.
if err := engine.Configure().SpotFundsGlobalLimitMode(
	policies.SpotFundsPolicyName,
	policies.SpotFundsLimitModeTrackOnly,
); err != nil {
	return err
}
reservation, rejects, err := engine.ExecutePreTrade(order)
if err != nil {
	return err
}
if rejects != nil {
	return fmt.Errorf("unexpected rejects: %v", rejects)
}
reservation.CommitAndClose() // available: 1 000 - 2 000 = -1 000

// Restore Enforce: available is negative - still rejected.
if err := engine.Configure().SpotFundsGlobalLimitMode(
	policies.SpotFundsPolicyName,
	policies.SpotFundsLimitModeEnforce,
); err != nil {
	return err
}
unexpected, rejects, err = engine.ExecutePreTrade(order)
if err != nil {
	return err
}
if unexpected != nil {
	unexpected.Close()
}
if len(rejects) != 1 || rejects[0].Reason != "spot funds insufficient" {
	return fmt.Errorf("unexpected rejects: %v", rejects)
}
fmt.Println(rejects[0].Reason) // "spot funds insufficient"
```

</details>

<details><summary>Python</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_wiki.py -->
```python
import openpit
import openpit.pretrade.policies

engine = (
    openpit.Engine.builder()
    .no_sync()
    .builtin(openpit.pretrade.policies.build_spot_funds())
    .build()
)

account_id = openpit.param.AccountId.from_int(99224416)
# Seed 1 000 USD - not enough for 10 AAPL @ 200 (= 2 000 notional).
seed = openpit.AccountAdjustment(
    operation=openpit.AccountAdjustmentBalanceOperation(asset="USD"),
    amount=openpit.AccountAdjustmentAmount(
        balance=openpit.param.AdjustmentAmount.absolute(
            openpit.param.PositionSize(1000)
        )
    ),
)
engine.apply_account_adjustment(account_id=account_id, adjustments=[seed])

order = openpit.Order(
    operation=openpit.OrderOperation(
        instrument=openpit.Instrument("AAPL", "USD"),
        account_id=account_id,
        side=openpit.param.Side.BUY,
        trade_amount=openpit.param.TradeAmount.quantity("10"),
        price=openpit.param.Price("200"),
    ),
)

# Default Enforce: 2 000 notional exceeds 1 000 available - rejected.
result = engine.execute_pre_trade(order=order)
assert not result.ok
assert result.rejects[0].reason == "spot funds insufficient"

# Switch to TrackOnly: the same order now passes and reserves against
# deficit.
engine.configure().spot_funds(
    openpit.pretrade.policies.SpotFundsBuilder.NAME,
    global_limit_mode=openpit.pretrade.policies.SpotFundsLimitMode.TRACK_ONLY,
)
result = engine.execute_pre_trade(order=order)
assert result.ok
result.reservation.commit()  # available: 1 000 - 2 000 = -1 000

# Restore Enforce: available is negative - still rejected.
engine.configure().spot_funds(
    openpit.pretrade.policies.SpotFundsBuilder.NAME,
    global_limit_mode=openpit.pretrade.policies.SpotFundsLimitMode.ENFORCE,
)
result = engine.execute_pre_trade(order=order)
assert not result.ok
assert result.rejects[0].reason == "spot funds insufficient"
```

</details>

<details><summary>JavaScript</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/configure.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { TradeAmount } from "@openpit/engine/param";
import { type OrderInit } from "@openpit/engine/model";
import { AdjustmentAmount } from "@openpit/engine/param";
import {
  buildSpotFunds,
  SpotFundsBuilder,
  SpotFundsLimitMode,
} from "@openpit/engine/pretrade/policies";

const accountId = 99_224_416n;
const engine = Engine.builder().builtin(buildSpotFunds()).build();

// Seed 1 000 USD - not enough for 10 AAPL @ 200 (= 2 000 notional).
engine.applyAccountAdjustment(accountId, [
  {
    operation: { asset: "USD" },
    amount: { balance: AdjustmentAmount.absolute("1000") },
  },
]);

const order = (): OrderInit => ({
  operation: {
    underlyingAsset: "AAPL",
    settlementAsset: "USD",
    accountId,
    side: "BUY",
    tradeAmount: TradeAmount.quantity("10"),
    price: "200",
  },
});

// Default Enforce: 2 000 notional exceeds 1 000 available - rejected.
let result = engine.executePreTrade(order());
console.log(result.rejects[0]!.reason); // "spot funds insufficient"

// Switch to TrackOnly: the same order now passes and reserves against
// deficit.
engine.configure().spotFunds(SpotFundsBuilder.NAME, {
  globalLimitMode: SpotFundsLimitMode.TrackOnly,
});
result = engine.executePreTrade(order());
if (!result.ok) {
  throw new Error("unexpected rejects");
}
const reservation = result.reservation;
if (reservation === undefined) {
  throw new Error("accepted execute result is missing its reservation");
}
reservation.commit(); // available: 1 000 - 2 000 = -1 000

// Restore Enforce: available is negative - still rejected.
engine.configure().spotFunds(SpotFundsBuilder.NAME, {
  globalLimitMode: SpotFundsLimitMode.Enforce,
});
result = engine.executePreTrade(order());
console.log(result.rejects[0]!.reason); // "spot funds insufficient"
```

</details>

<details><summary>C++</summary>

Include `<stdexcept>` for the error checks.

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/dynamic_policy_reconfiguration_test.cpp -->
```cpp
namespace aa = openpit::accountadjustment;
namespace policies = openpit::pretrade::policies;
using openpit::param::AccountId;
using openpit::param::AdjustmentAmount;
using openpit::param::PositionSize;
using openpit::param::Price;
using openpit::param::Quantity;

openpit::EngineBuilder builder(openpit::SyncPolicy::None);
builder.Add(policies::SpotFundsPolicy{});
openpit::Engine engine = builder.Build();

const AccountId account = AccountId::FromUint64(99224416);
// Seed 1 000 USD - not enough for 10 AAPL @ 200 (= 2 000 notional).
aa::AccountAdjustment seed;
aa::BalanceOperation balanceOp;
balanceOp.asset = ::openpit::param::Asset("USD");
seed.operation = aa::Operation::OfBalance(std::move(balanceOp));
aa::Amount seedAmount;
seedAmount.balance =
    AdjustmentAmount::Absolute(PositionSize::FromString("1000"));
seed.amount = std::move(seedAmount);

const openpit::AdjustmentResult seedResult =
    engine.ApplyAccountAdjustment(account,
                                  std::vector<aa::AccountAdjustment>{seed});
if (!seedResult.Passed()) {
  throw std::runtime_error("balance adjustment rejected");
}

openpit::model::Order order;
openpit::model::OrderOperation op;
op.instrument = openpit::model::Instrument(::openpit::param::Asset("AAPL"),
                                           ::openpit::param::Asset("USD"));
op.accountId = account;
op.side = openpit::model::Side::Buy;
op.tradeAmount =
    openpit::model::TradeAmount::OfQuantity(Quantity::FromString("10"));
op.price = Price::FromString("200");
order.operation = std::move(op);

// Default Enforce: 2 000 notional exceeds 1 000 available - rejected.
openpit::pretrade::ExecuteResult rejected = engine.ExecutePreTrade(order);
if (rejected.Passed() || rejected.rejects.size() != 1 ||
    rejected.rejects.front().reason != "spot funds insufficient") {
  throw std::logic_error("expected an insufficient funds rejection");
}
std::cout << rejected.rejects.front().reason << "\n";

// Switch to TrackOnly: the same order now passes and reserves against deficit.
engine.Configure().SpotFundsGlobalLimitMode(
    policies::SpotFundsPolicyName, policies::SpotFundsLimitMode::TrackOnly);
openpit::pretrade::ExecuteResult accepted = engine.ExecutePreTrade(order);
if (!accepted.Passed()) {
  throw std::runtime_error("unexpected order rejection");
}
accepted.reservation->Commit();  // available: 1 000 - 2 000 = -1 000

// Restore Enforce: available is negative - still rejected.
engine.Configure().SpotFundsGlobalLimitMode(
    policies::SpotFundsPolicyName, policies::SpotFundsLimitMode::Enforce);
rejected = engine.ExecutePreTrade(order);
if (rejected.Passed() || rejected.rejects.size() != 1 ||
    rejected.rejects.front().reason != "spot funds insufficient") {
  throw std::logic_error("expected an insufficient funds rejection");
}
std::cout << rejected.rejects.front().reason << "\n";
```

</details>

<details><summary>Rust</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_wiki.rs -->
```rust
use openpit::param::{
    AccountId, AdjustmentAmount, Asset, PositionSize, Price, Quantity, Side, TradeAmount,
};
use openpit::pretrade::policies::{SpotFundsConfigError, SpotFundsPolicy, SpotFundsSettings};
use openpit::pretrade::SpotFundsLimitMode;
use openpit::{
    AccountAdjustmentAmount, AccountAdjustmentBalanceOperation, AccountAdjustmentBounds,
    Engine, FullSync, Instrument, OrderOperation, SpotFundsMarketData, SpotFundsPricingSource,
    WithAccountAdjustmentAmount, WithAccountAdjustmentBalanceOperation,
    WithAccountAdjustmentBounds, WithExecutionReportFillDetails, WithExecutionReportOperation,
};

type SpotReport = WithExecutionReportOperation<WithExecutionReportFillDetails<()>>;
type SpotAdjustment = WithAccountAdjustmentAmount<
    WithAccountAdjustmentBounds<
        WithAccountAdjustmentBalanceOperation<openpit::AccountAdjustmentAmount>,
    >,
>;

let builder = Engine::builder::<OrderOperation, SpotReport, SpotAdjustment>().full_sync();
let policy = SpotFundsPolicy::<FullSync, FullSync>::new(
    SpotFundsSettings::new(0, SpotFundsPricingSource::Mark, [])?,
    None::<SpotFundsMarketData<FullSync>>,
    builder.storage_builder(),
);
let engine = builder.pre_trade(policy).build()?;

let account = AccountId::from_u64(99224416);
// Seed 1 000 USD - not enough for 10 AAPL @ 200 (= 2 000 notional).
let seed = WithAccountAdjustmentAmount {
    inner: WithAccountAdjustmentBounds {
        inner: WithAccountAdjustmentBalanceOperation {
            inner: AccountAdjustmentAmount::default(),
            operation: AccountAdjustmentBalanceOperation {
                asset: Asset::new("USD")?,
                average_entry_price: None,
            },
        },
        bounds: AccountAdjustmentBounds::default(),
    },
    amount: AccountAdjustmentAmount {
        balance: Some(AdjustmentAmount::Absolute(PositionSize::from_str("1000")?)),
        held: None,
        incoming: None,
    },
};
engine.apply_account_adjustment(account, &[seed])?;

let order = OrderOperation {
    instrument: Instrument::new(Asset::new("AAPL")?, Asset::new("USD")?),
    account_id: account,
    side: Side::Buy,
    trade_amount: TradeAmount::Quantity(Quantity::from_str("10")?),
    price: Some(Price::from_str("200")?),
};

// Default Enforce: 2 000 notional exceeds 1 000 available - rejected.
let rejects = engine
    .execute_pre_trade(order.clone())
    .err()
    .expect("enforce must reject insufficient funds");
assert_eq!(rejects[0].reason, "spot funds insufficient");

// Switch to TrackOnly: the same order now passes and reserves against
// deficit.
let name = SpotFundsPolicy::<FullSync, FullSync>::NAME;
engine
    .configure()
    .spot_funds::<SpotFundsConfigError>(name, |settings| {
        settings.set_global_limit_mode(SpotFundsLimitMode::TrackOnly);
        Ok(())
    })?;
engine.execute_pre_trade(order.clone())?.commit(); // available: -1 000

// Restore Enforce: available is negative - still rejected.
engine
    .configure()
    .spot_funds::<SpotFundsConfigError>(name, |settings| {
        settings.set_global_limit_mode(SpotFundsLimitMode::Enforce);
        Ok(())
    })?;
let rejects = engine
    .execute_pre_trade(order)
    .err()
    .expect("enforce must reject negative available");
assert_eq!(rejects[0].reason, "spot funds insufficient");
```

</details>

## Spot Funds: Per-Account Limit Mode

A per-account override pins the mode for one account regardless of the global
setting. Passing `None` (Go: `optional.None`; Python: `mode=None`) clears the
override so the cascade falls through to the account-group or global tier.

The example below keeps the global mode at Enforce and pins one account to
TrackOnly so that account's under-funded orders pass while the default
rejection logic stays in effect for all other accounts. Clearing the pin
restores the cascade fall-through and the account is gated again.

<details><summary>Go</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_wiki_test.go -->
```go
engine, err := openpit.NewEngineBuilder().
	FullSync().
	Builtin(policies.BuildSpotFunds()).
	Build()
if err != nil {
	return err
}
defer engine.Stop()

accountID := param.NewAccountIDFromUint64(99224416)
// Seed 1 000 USD - not enough for 10 AAPL @ 200 (= 2 000 notional).
usd, _ := param.NewAsset("USD")
total, _ := param.NewPositionSizeFromString("1000")
seed, err := model.NewAccountAdjustmentFromValues(model.AccountAdjustmentValues{
	BalanceOperation: optional.Some(
		model.NewAccountAdjustmentBalanceOperationFromValues(
			model.AccountAdjustmentBalanceOperationValues{Asset: optional.Some(usd)},
		),
	),
	Amount: optional.Some(
		model.NewAccountAdjustmentAmountFromValues(model.AccountAdjustmentAmountValues{
			Balance: optional.Some(param.NewAbsoluteAdjustmentAmount(total)),
		}),
	),
})
if err != nil {
	return err
}
seedResult, err := engine.ApplyAccountAdjustment(
	accountID, []model.AccountAdjustment{seed},
)
if err != nil {
	return err
}
if seedResult.BatchError.IsSet() {
	return fmt.Errorf("adjustment rejected: %v", seedResult.BatchError)
}

aapl, _ := param.NewAsset("AAPL")
price, _ := param.NewPriceFromString("200")
qty, _ := param.NewQuantityFromString("10")
order := model.NewOrder()
op := order.EnsureOperationView()
op.SetInstrument(param.NewInstrument(aapl, usd))
op.SetAccountID(accountID)
op.SetSide(param.SideBuy)
op.SetTradeAmount(param.NewQuantityTradeAmount(qty))
op.SetPrice(price)

// Global Enforce: under-funded buy is rejected.
unexpected, rejects, err := engine.ExecutePreTrade(order)
if err != nil {
	return err
}
if unexpected != nil {
	unexpected.Close()
}
if len(rejects) != 1 || rejects[0].Reason != "spot funds insufficient" {
	return fmt.Errorf("unexpected rejects: %v", rejects)
}
fmt.Println(rejects[0].Reason) // "spot funds insufficient"

// Pin this account to TrackOnly: per-account override wins over global
// Enforce.
if err := engine.Configure().SpotFundsAccountLimitMode(
	policies.SpotFundsPolicyName,
	accountID,
	optional.Some(policies.SpotFundsLimitModeTrackOnly),
); err != nil {
	return err
}
reservation, rejects, err := engine.ExecutePreTrade(order)
if err != nil {
	return err
}
if rejects != nil {
	return fmt.Errorf("unexpected rejects: %v", rejects)
}
reservation.CommitAndClose() // reservation recorded despite insufficient funds

// Clear the per-account override: cascade falls back to global Enforce.
if err := engine.Configure().SpotFundsAccountLimitMode(
	policies.SpotFundsPolicyName,
	accountID,
	optional.None[policies.SpotFundsLimitMode](),
); err != nil {
	return err
}
unexpected, rejects, err = engine.ExecutePreTrade(order)
if err != nil {
	return err
}
if unexpected != nil {
	unexpected.Close()
}
if len(rejects) != 1 || rejects[0].Reason != "spot funds insufficient" {
	return fmt.Errorf("unexpected rejects: %v", rejects)
}
fmt.Println(rejects[0].Reason) // "spot funds insufficient"
```

</details>

<details><summary>Python</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_wiki.py -->
```python
import openpit
import openpit.pretrade.policies

engine = (
    openpit.Engine.builder()
    .no_sync()
    .builtin(openpit.pretrade.policies.build_spot_funds())
    .build()
)

account_id = openpit.param.AccountId.from_int(99224416)
# Seed 1 000 USD - not enough for 10 AAPL @ 200 (= 2 000 notional).
seed = openpit.AccountAdjustment(
    operation=openpit.AccountAdjustmentBalanceOperation(asset="USD"),
    amount=openpit.AccountAdjustmentAmount(
        balance=openpit.param.AdjustmentAmount.absolute(
            openpit.param.PositionSize(1000)
        )
    ),
)
engine.apply_account_adjustment(account_id=account_id, adjustments=[seed])

order = openpit.Order(
    operation=openpit.OrderOperation(
        instrument=openpit.Instrument("AAPL", "USD"),
        account_id=account_id,
        side=openpit.param.Side.BUY,
        trade_amount=openpit.param.TradeAmount.quantity("10"),
        price=openpit.param.Price("200"),
    ),
)

# Global Enforce: under-funded buy is rejected.
result = engine.execute_pre_trade(order=order)
assert not result.ok
assert result.rejects[0].reason == "spot funds insufficient"

# Pin this account to TrackOnly: per-account override wins over global
# Enforce.
engine.configure().spot_funds(
    openpit.pretrade.policies.SpotFundsBuilder.NAME,
    account_limit_modes=[
        openpit.pretrade.policies.SpotFundsLimitModeAccountEntry(
            account_id=account_id,
            mode=openpit.pretrade.policies.SpotFundsLimitMode.TRACK_ONLY,
        )
    ],
)
result = engine.execute_pre_trade(order=order)
assert result.ok
result.reservation.commit()  # reservation recorded despite insufficient funds

# Clear the per-account override: cascade falls back to global Enforce.
engine.configure().spot_funds(
    openpit.pretrade.policies.SpotFundsBuilder.NAME,
    account_limit_modes=[
        openpit.pretrade.policies.SpotFundsLimitModeAccountEntry(
            account_id=account_id,
            mode=None,
        )
    ],
)
result = engine.execute_pre_trade(order=order)
assert not result.ok
assert result.rejects[0].reason == "spot funds insufficient"
```

</details>

<details><summary>JavaScript</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/configure.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { TradeAmount } from "@openpit/engine/param";
import { type OrderInit } from "@openpit/engine/model";
import { AdjustmentAmount } from "@openpit/engine/param";
import {
  buildSpotFunds,
  SpotFundsBuilder,
  SpotFundsLimitMode,
} from "@openpit/engine/pretrade/policies";

const accountId = 99_224_416n;
const engine = Engine.builder().builtin(buildSpotFunds()).build();

// Seed 1 000 USD - not enough for 10 AAPL @ 200 (= 2 000 notional).
engine.applyAccountAdjustment(accountId, [
  {
    operation: { asset: "USD" },
    amount: { balance: AdjustmentAmount.absolute("1000") },
  },
]);

const order = (): OrderInit => ({
  operation: {
    underlyingAsset: "AAPL",
    settlementAsset: "USD",
    accountId,
    side: "BUY",
    tradeAmount: TradeAmount.quantity("10"),
    price: "200",
  },
});

// Global Enforce: under-funded buy is rejected.
let result = engine.executePreTrade(order());
console.log(result.rejects[0]!.reason); // "spot funds insufficient"

// Pin this account to TrackOnly: per-account override wins over global
// Enforce.
engine.configure().spotFunds(SpotFundsBuilder.NAME, {
  accountLimitModes: [
    { accountId, mode: SpotFundsLimitMode.TrackOnly },
  ],
});
result = engine.executePreTrade(order());
if (!result.ok) {
  throw new Error("unexpected rejects");
}
const reservation = result.reservation;
if (reservation === undefined) {
  throw new Error("accepted execute result is missing its reservation");
}
reservation.commit(); // reservation recorded despite insufficient funds

// Clear the per-account override: cascade falls back to global Enforce.
engine.configure().spotFunds(SpotFundsBuilder.NAME, {
  accountLimitModes: [{ accountId, mode: null }],
});
result = engine.executePreTrade(order());
console.log(result.rejects[0]!.reason); // "spot funds insufficient"
```

</details>

<details><summary>C++</summary>

Include `<stdexcept>` for the error checks.

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/dynamic_policy_reconfiguration_test.cpp -->
```cpp
namespace aa = openpit::accountadjustment;
namespace policies = openpit::pretrade::policies;
using openpit::param::AccountId;
using openpit::param::AdjustmentAmount;
using openpit::param::PositionSize;
using openpit::param::Price;
using openpit::param::Quantity;

openpit::EngineBuilder builder(openpit::SyncPolicy::None);
builder.Add(policies::SpotFundsPolicy{});
openpit::Engine engine = builder.Build();

const AccountId account = AccountId::FromUint64(99224416);
// Seed 1 000 USD - not enough for 10 AAPL @ 200 (= 2 000 notional).
aa::AccountAdjustment seed;
aa::BalanceOperation balanceOp;
balanceOp.asset = ::openpit::param::Asset("USD");
seed.operation = aa::Operation::OfBalance(std::move(balanceOp));
aa::Amount seedAmount;
seedAmount.balance =
    AdjustmentAmount::Absolute(PositionSize::FromString("1000"));
seed.amount = std::move(seedAmount);

const openpit::AdjustmentResult seedResult =
    engine.ApplyAccountAdjustment(account,
                                  std::vector<aa::AccountAdjustment>{seed});
if (!seedResult.Passed()) {
  throw std::runtime_error("balance adjustment rejected");
}

openpit::model::Order order;
openpit::model::OrderOperation op;
op.instrument = openpit::model::Instrument(::openpit::param::Asset("AAPL"),
                                           ::openpit::param::Asset("USD"));
op.accountId = account;
op.side = openpit::model::Side::Buy;
op.tradeAmount =
    openpit::model::TradeAmount::OfQuantity(Quantity::FromString("10"));
op.price = Price::FromString("200");
order.operation = std::move(op);

// Global Enforce: under-funded buy is rejected.
openpit::pretrade::ExecuteResult rejected = engine.ExecutePreTrade(order);
if (rejected.Passed() || rejected.rejects.size() != 1 ||
    rejected.rejects.front().reason != "spot funds insufficient") {
  throw std::logic_error("expected an insufficient funds rejection");
}
std::cout << rejected.rejects.front().reason << "\n";

// Pin this account to TrackOnly: per-account override wins over global
// Enforce.
engine.Configure().SpotFundsAccountLimitMode(
    policies::SpotFundsPolicyName, account,
    policies::SpotFundsLimitMode::TrackOnly);
openpit::pretrade::ExecuteResult accepted = engine.ExecutePreTrade(order);
if (!accepted.Passed()) {
  throw std::runtime_error("unexpected order rejection");
}
// Reservation recorded despite insufficient funds.
accepted.reservation->Commit();

// Clear the per-account override: cascade falls back to global Enforce.
engine.Configure().SpotFundsAccountLimitMode(
    policies::SpotFundsPolicyName, account, std::nullopt);
rejected = engine.ExecutePreTrade(order);
if (rejected.Passed() || rejected.rejects.size() != 1 ||
    rejected.rejects.front().reason != "spot funds insufficient") {
  throw std::logic_error("expected an insufficient funds rejection");
}
std::cout << rejected.rejects.front().reason << "\n";
```

</details>

<details><summary>Rust</summary>

<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_wiki.rs -->
```rust
use openpit::param::{
    AccountId, AdjustmentAmount, Asset, PositionSize, Price, Quantity, Side, TradeAmount,
};
use openpit::pretrade::policies::{SpotFundsConfigError, SpotFundsPolicy, SpotFundsSettings};
use openpit::pretrade::SpotFundsLimitMode;
use openpit::{
    AccountAdjustmentAmount, AccountAdjustmentBalanceOperation, AccountAdjustmentBounds,
    Engine, FullSync, Instrument, OrderOperation, SpotFundsMarketData, SpotFundsPricingSource,
    WithAccountAdjustmentAmount, WithAccountAdjustmentBalanceOperation,
    WithAccountAdjustmentBounds, WithExecutionReportFillDetails, WithExecutionReportOperation,
};

type SpotReport = WithExecutionReportOperation<WithExecutionReportFillDetails<()>>;
type SpotAdjustment = WithAccountAdjustmentAmount<
    WithAccountAdjustmentBounds<
        WithAccountAdjustmentBalanceOperation<openpit::AccountAdjustmentAmount>,
    >,
>;

let builder = Engine::builder::<OrderOperation, SpotReport, SpotAdjustment>().full_sync();
let policy = SpotFundsPolicy::<FullSync, FullSync>::new(
    SpotFundsSettings::new(0, SpotFundsPricingSource::Mark, [])?,
    None::<SpotFundsMarketData<FullSync>>,
    builder.storage_builder(),
);
let engine = builder.pre_trade(policy).build()?;

let account = AccountId::from_u64(99224416);
// Seed 1 000 USD - not enough for 10 AAPL @ 200 (= 2 000 notional).
let seed = WithAccountAdjustmentAmount {
    inner: WithAccountAdjustmentBounds {
        inner: WithAccountAdjustmentBalanceOperation {
            inner: AccountAdjustmentAmount::default(),
            operation: AccountAdjustmentBalanceOperation {
                asset: Asset::new("USD")?,
                average_entry_price: None,
            },
        },
        bounds: AccountAdjustmentBounds::default(),
    },
    amount: AccountAdjustmentAmount {
        balance: Some(AdjustmentAmount::Absolute(PositionSize::from_str("1000")?)),
        held: None,
        incoming: None,
    },
};
engine.apply_account_adjustment(account, &[seed])?;

let order = OrderOperation {
    instrument: Instrument::new(Asset::new("AAPL")?, Asset::new("USD")?),
    account_id: account,
    side: Side::Buy,
    trade_amount: TradeAmount::Quantity(Quantity::from_str("10")?),
    price: Some(Price::from_str("200")?),
};

// Global Enforce: under-funded buy is rejected.
let rejects = engine
    .execute_pre_trade(order.clone())
    .err()
    .expect("enforce must reject insufficient funds");
assert_eq!(rejects[0].reason, "spot funds insufficient");

// Pin this account to TrackOnly: per-account override wins over global
// Enforce.
let name = SpotFundsPolicy::<FullSync, FullSync>::NAME;
engine
    .configure()
    .spot_funds::<SpotFundsConfigError>(name, |settings| {
        settings.set_account_limit_mode(account, Some(SpotFundsLimitMode::TrackOnly));
        Ok(())
    })?;
engine.execute_pre_trade(order.clone())?.commit(); // reservation recorded

// Clear the per-account override: cascade falls back to global Enforce.
engine
    .configure()
    .spot_funds::<SpotFundsConfigError>(name, |settings| {
        settings.set_account_limit_mode(account, None);
        Ok(())
    })?;
let rejects = engine
    .execute_pre_trade(order)
    .err()
    .expect("enforce must reject after pin is cleared");
assert_eq!(rejects[0].reason, "spot funds insufficient");
```

</details>

## Spot Funds: Position Limit

No binding's builder takes a [position limit](Spot-Funds#position-limit); the
bindings pin, replace, or clear one at runtime per `(account, asset, mode)`:

- **Go**: `engine.Configure().SpotFundsPositionLimit(name, accountID, asset,
  mode, limit)` with `mode reject.RuleMode`; `optional.None` clears only that
  mode.
- **Python**: `engine.configure().spot_funds(name, position_limits=[...])` with
  `SpotFundsPositionLimitEntry` items; each entry carries `mode: RuleMode | None`
  and requires `limit`. `limit=None` clears only that mode.
- **JavaScript**: `engine.configure().spotFunds(name, {
  positionLimits: [...] })` with `SpotFundsPositionLimitEntry` items; each
  entry has `mode?: RuleMode | null` and requires `limit`.
  `limit: null` clears only that mode.
- **C++**: `engine.Configure().SpotFundsPositionLimit(name, accountId, asset,
  mode, limit)` with `reject::RuleMode mode`; `std::nullopt` clears only that
  mode.
- **C**: `openpit_engine_configure_spot_funds_position_limit` takes `mode`
  of type `OpenPitPretradeRuleMode` immediately after `asset`;
  `has_limit = false` clears only that mode.
- **Rust**: `settings.set_position_limit(account_id, asset, mode, limit)` inside
  `engine.configure().spot_funds(name, |settings| ...)`; `None` clears only
  that mode. `settings.set_position_limits(...)` applies an iterable of
  `(AccountId, Asset, RuleMode, Option<Quantity>)` atomically; a repeated key
  returns `SpotFundsConfigError::DuplicatePositionLimit` with nothing applied.
  Both setters also work on `SpotFundsSettings` before `SpotFundsPolicy::new`.

See [Spot Funds - Rule Mode by Binding](Spot-Funds#rule-mode-by-binding) for
accepted values, defaults, and invalid-value errors.

Python's `position_limits` and JavaScript's `positionLimits` lists apply
atomically: a repeated `(account, asset, mode)` raises or throws
`PolicyConfigureError`, and the whole call fails with nothing applied.
Clearing one mode leaves other modes untouched. A change applies from the
next order and does not re-evaluate open reservations.

## Spot Funds: Short Limit

A [short limit](Spot-Funds#short-limit) is independent of the position limit
and uses the same account, asset, mode, quantity and clearing conventions. No
binding's builder takes one; the bindings pin, replace, or clear one at
runtime per `(account, asset, mode)`:

- **Go**: `engine.Configure().SpotFundsShortLimit(name, accountID, asset,
  mode, limit)` with `mode reject.RuleMode`; `optional.None` clears only that
  mode.
- **Python**: `engine.configure().spot_funds(name, short_limits=[...])` with
  `SpotFundsPositionLimitEntry` items; each entry carries `mode: RuleMode | None`
  and requires `limit`. `limit=None` clears only that mode.
- **JavaScript**: `engine.configure().spotFunds(name, {
  shortLimits: [...] })` with `SpotFundsPositionLimitEntry` items; each entry
  has `mode?: RuleMode | null` and requires `limit`. `limit: null` clears only
  that mode.
- **C++**: `engine.Configure().SpotFundsShortLimit(name, accountId, asset,
  mode, limit)` with `reject::RuleMode mode`; `std::nullopt` clears only that
  mode.
- **C**: `openpit_engine_configure_spot_funds_short_limit` takes `mode` of
  type `OpenPitPretradeRuleMode` immediately after `asset`;
  `has_limit = false` clears only that mode.
- **Rust**: `settings.set_short_limit(account_id, asset, mode, limit)` inside
  `engine.configure().spot_funds(name, |settings| ...)`; `None` clears only
  that mode. `settings.set_short_limits(...)` applies an iterable of
  `(AccountId, Asset, RuleMode, Option<Quantity>)` atomically; a repeated key
  returns `SpotFundsConfigError::DuplicateShortLimit` with nothing applied.
  Both setters also work on `SpotFundsSettings` before `SpotFundsPolicy::new`.

Python's `short_limits` and JavaScript's `shortLimits` lists apply atomically:
a repeated `(account, asset, mode)` raises or throws `PolicyConfigureError`,
and the whole call fails with nothing applied. Setting both limits for the
same key in their respective lists is valid. Clearing the last mode of an
asset restores the ordinary funds check on its sales. A change applies from
the next order and does not re-evaluate open reservations.

## Spot Funds: Unrealized and Total PnL Bounds

The four [additional PnL axes](Spot-Funds#unrealized-and-total-pnl-bounds) are
independent of the realized bounds and have no builder option in any binding.
The `pnl_bounds_kill_switch` preset does not configure them. Retune through:

- **Go**: `engine.Configure().SpotFundsPnlBoundsAxis(name, axis,
  globalBarriers, accountGroupBarriers, accountBarriers)`; `nil` leaves a tier
  unchanged, a non-nil slice replaces every mode, and a non-nil empty slice
  clears it.
- **C**: `openpit_engine_configure_spot_funds_pnl_bounds_axis`; `has_global`
  false leaves the global tier unchanged, true replaces it with `global` plus
  `global_len`, and true with zero length clears it.
- **Rust**: `settings.set_pnl_axis_global_barriers(axis, barriers)`,
  `settings.set_pnl_axis_account_group_barriers(axis, barriers)`, and
  `settings.set_pnl_axis_account_barriers(axis, barriers)` inside
  `engine.configure().spot_funds(name, |settings| ...)`. The same setters also
  work on `SpotFundsSettings` before `SpotFundsPolicy::new`. Omitting a setter
  leaves its tier unchanged; a list replaces every mode and `[]` clears it.

Python, JavaScript and C++ do not expose these axes yet. The selected axis uses
the realized retune's tier PATCH semantics and duplicate-key validation, and
returns per-account outcomes only for blocks newly recorded by the call.
For a `Reject`-mode instance, numeric breaches block only for `Reject`
barriers; halts and account-tier currency mismatches block in any rule mode.
Review-mode numeric breaches record no block or review mark during a retune.

## Related Pages

- [Policies](Policies): built-in controls and the policy catalog
- [Policy API](Policy-API): custom policy interfaces and rollback patterns
- [Pre-trade Pipeline](Pre-trade-Pipeline): request and reservation semantics
- [Spot Funds](Spot-Funds): per-account funds policy and its settings
- [Reject Codes](Reject-Codes): standard business reject codes
