# Getting Started

This page shows the smallest useful Rust integration of `openpit` and explains
the ownership boundary between the SDK and the host trading system.

## 1. Add the dependency

```toml
[dependencies]
openpit = "0.1.0"
```

## 2. Configure the engine

Build the engine once during platform initialization. Policies are evaluated in
registration order.

The example below uses an `AAPL` instrument that settles in `USD`. The
settlement asset matters because P&L barriers, fees, and notional limits are
expressed in that asset.

```rust
use std::time::Duration;

use openpit::param::{Asset, Pnl, Price, Quantity, Side, Volume};
use openpit::pretrade::policies::{OrderSizeLimit, OrderSizeLimitPolicy};
use openpit::pretrade::policies::OrderValidationPolicy;
use openpit::pretrade::policies::PnlKillSwitchPolicy;
use openpit::pretrade::policies::RateLimitPolicy;
use openpit::pretrade::ExecutionReport;
use openpit::{Engine, Instrument, Order};


let usd = Asset::new("USD").expect("asset code must be valid");

let pnl = PnlKillSwitchPolicy::new(
    (usd.clone(), Pnl::from_str("1000").expect("valid literal")),
    [],
);
// Halt USD-settled trading after 1000 of realized losses.

let rate = RateLimitPolicy::new(100, Duration::from_secs(1));

let size = OrderSizeLimitPolicy::new(
    OrderSizeLimit {
        settlement_asset: usd.clone(),
        max_quantity: Quantity::from_str("500").expect("valid literal"),
        max_notional: Volume::from_str("100000").expect("valid literal"),
    },
    [],
);

let engine = Engine::builder()
    .check_pre_trade_start_policy(OrderValidationPolicy::new())
    .check_pre_trade_start_policy(pnl)
    .check_pre_trade_start_policy(rate)
    .check_pre_trade_start_policy(size)
    .build()
    .expect("engine config must be valid");
```

## 3. Submit an order

```rust
let order = Order {
    instrument: Instrument::new(
        Asset::new("AAPL").expect("asset code must be valid"),
        usd.clone(),
    ),
    side: Side::Buy,
    quantity: Quantity::from_str("100").expect("valid literal"),
    price: Price::from_str("185").expect("valid literal"),
};

let request = match engine.start_pre_trade(order) {
    Ok(request) => request,
    Err(reject) => {
        eprintln!(
            "rejected by {} [{} / {:?}]: {} ({})",
            reject.policy, reject.code, reject.scope, reject.reason, reject.details
        );
        return;
    }
};

let reservation = match request.execute() {
    Ok(reservation) => reservation,
    Err(rejects) => {
        for reject in &rejects {
            eprintln!(
                "rejected by {} [{} / {:?}]: {} ({})",
                reject.policy, reject.code, reject.scope, reject.reason, reject.details
            );
        }
        return;
    }
};

// The host system decides when the reservation becomes real state.
reservation.commit(); // or rollback()
```

## 4. Feed back execution results

After an execution is known, send the realized outcome back into the engine so
that cumulative policies can update their state.

```rust
use openpit::param::Fee;

let report = ExecutionReport {
    instrument: Instrument::new(
        Asset::new("AAPL").expect("asset code must be valid"),
        usd,
    ),
    pnl: Pnl::from_str("-50").expect("valid literal"),
    fee: Fee::from_str("3").expect("valid literal"),
};

let result = engine.apply_execution_report(&report);
if result.kill_switch_triggered {
    eprintln!("kill switch triggered; halt further trading");
}
```

## Operational notes

- The engine is in-memory. Persistence of positions, balances, or reservation
  state belongs to the caller.
- `Engine` is not thread-safe. If multiple threads share it, external
  synchronization is required.
- `ExecutionReport` carries realized outcomes only. Pit does not calculate P&L
  from fills or market data on its own.

## Related pages

- [Architecture](en-Architecture) — engine model and crate layout
- [Pre-trade Pipeline](en-Pre-trade-Pipeline) — request lifecycle in detail
- [Policies](en-Policies) — behavior of the built-in controls
