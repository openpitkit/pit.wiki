<!-- markdownlint-disable MD033 MD013 -->
# Domain Types

Pit uses domain-specific value types so that quantities, prices, fees, P&L,
cash flow, and identifiers are not mixed accidentally.

## Public Types

| Concept | Meaning | Rust | Python |
| --- | --- | --- | --- |
| AccountId | Type-safe account identifier | `openpit::param::AccountId` | `openpit.param.AccountId` |
| Asset | Asset or currency identifier such as `AAPL` or `USD` | `openpit::param::Asset` | `openpit.param.Asset` |
| Side | Trade direction: buy or sell | `openpit::param::Side` | `openpit.param.Side` |
| PositionSide | Hedge-mode leg: long or short | `openpit::param::PositionSide` | `openpit.param.PositionSide` |
| Quantity | Requested or filled size in instrument units | `openpit::param::Quantity` | `openpit.param.Quantity` |
| Price | Signed per-unit price | `openpit::param::Price` | `openpit.param.Price` |
| PnL | Realized profit or loss in the settlement asset | `openpit::param::Pnl` | `openpit.param.Pnl` |
| Fee | Fee paid or rebate received in the settlement asset | `openpit::param::Fee` | `openpit.param.Fee` |
| Volume | Absolute monetary size, usually order notional | `openpit::param::Volume` | `openpit.param.Volume` |
| CashFlow | Signed cash movement | `openpit::param::CashFlow` | `openpit.param.CashFlow` |
| PositionSize | Signed exposure size | `openpit::param::PositionSize` | `openpit.param.PositionSize` |
| AdjustmentAmount | Signed account-adjustment payload variant (`delta` or `absolute`) | `openpit::param::AdjustmentAmount` | `openpit.param.AdjustmentAmount` |
| PositionMode | Derivatives position accounting mode (`netting` or `hedged`) | `openpit::param::PositionMode` | `openpit.param.PositionMode` |
| Leverage | Per-order leverage multiplier | `openpit::param::Leverage` | `openpit.param.Leverage` and `openpit.Leverage` |
| FillType | Execution-event classification such as trade or liquidation | `openpit::param::FillType` | Not exposed |
| PositionEffect | Position action reported by the venue: open or close | `openpit::param::PositionEffect` | Not exposed |

## Account Identifiers

`AccountId` is designed optimized for speed and costs. Two constructors are
available:

- `from_u64`: zero cost, zero collision risk; preferred whenever the broker or
  venue assigns numeric account IDs.
- `from_str`: hashes the string with FNV-1a 64-bit; collisions are
  theoretically possible. Collision probability for `n` distinct account
  strings:

  | Accounts  | P(at least one collision) |
  | --------- | ------------------------- |
  | 1 000     | < 3 × 10⁻¹⁴               |
  | 10 000    | < 3 × 10⁻¹²               |
  | 100 000   | < 3 × 10⁻¹⁰               |
  | 1 000 000 | < 3 × 10⁻⁸                |

  See <http://www.isthe.com/chongo/tech/comp/fnv/> for the algorithm
  specification.

  If collision risk is unacceptable, maintain your own collision-free
  string→u64 mapping (e.g. a registry or a database sequence) and pass the
  resulting integer to `from_u64`.

## Sign Conventions

| Type | Positive | Negative |
| --- | --- | --- |
| `Pnl` | Profit | Loss |
| `Fee` | Fee paid | Rebate received |
| `CashFlow` | Inflow | Outflow |
| `PositionSize` | Long | Short |

`Quantity` and `Volume` can never be negative.

Orders use a single `trade_amount` field with context defined by its type
where the target technology supports that shape. Otherwise, integrations may
expose two separate fields/arguments (`quantity` and `volume`) with equivalent
semantics.

- `trade_amount` as `Quantity`: run the order by instrument amount
- `trade_amount` as `Volume`: run the order by settlement notional
- `Price` present: treat it as the worst execution price allowed
- `Price` absent: treat the order as market-price execution

This means:

- If a `Price` is provided, the engine must evaluate risk using that price as
  the worst possible price for the order.
- It does not matter whether the order is expressed as quantity-based or
  volume-based `trade_amount` — wherever a price is required for risk
  evaluation, the provided price must be treated as the worst-case price.
- If `Price` is not provided, the engine must obtain the current market price to
  evaluate the risk.
- If a market price cannot be obtained, the risk check must fail with an error
  indicating insufficient data to evaluate risk.

## Leverage

| Property | Value |
| --- | --- |
| Minimum | `1x` |
| Maximum | `3000x` |
| Step | `0.1x` |

## Numeric Behavior

Rust behavior:

- Checked arithmetic returns `Result<_, openpit::param::Error>`
- Rounded constructors accept an explicit `RoundingStrategy`
- `Price::calculate_volume(quantity)` and `Quantity::calculate_volume(price)`
  compute absolute notional as `|price| × quantity`

Python behavior:

- The public wrappers validate inputs and expose canonical string values through
  `.value`
- Invalid inputs raise `ValueError`
- `ParamKind` and `RoundingStrategy` are exposed as stable string constants

## Public Constants and Errors

Rust exposes:

- `openpit::param::ParamKind`
- `openpit::param::RoundingStrategy`
- `openpit::param::Error`

Python exposes:

- `openpit.param.ParamKind`
- `openpit.param.RoundingStrategy`

The Python wrappers do not expose the Rust arithmetic error enum directly.

### Example: Create Validated Values

<details>
<summary>Rust</summary>

```rust
use openpit::param::{Asset, Pnl, Price, Quantity};

let asset = Asset::new("AAPL").expect("asset code must be valid");
let quantity = Quantity::from_str("10.5").expect("quantity must be valid");
let price = Price::from_str("185").expect("price must be valid");
let pnl = Pnl::from_str("-12.5").expect("pnl must be valid");

assert_eq!(asset.as_ref(), "AAPL");
assert_eq!(quantity.to_string(), "10.5");
assert_eq!(price.to_string(), "185");
assert_eq!(pnl.to_string(), "-12.5");
```

</details>

<details>
<summary>Python</summary>

```python
import openpit

asset = openpit.param.Asset("AAPL")
quantity = openpit.param.Quantity("10.5")
price = openpit.param.Price(185)
pnl = openpit.param.Pnl(-12.5)

assert asset.value == "AAPL"
assert quantity.value == "10.5"
assert price.value == "185"
assert pnl.value == "-12.5"
```

</details>

### Example: Work With Directional Types

<details>
<summary>Rust</summary>

```rust
use openpit::param::{PositionSide, Side};

assert_eq!(Side::Buy.opposite(), Side::Sell);
assert_eq!(Side::Sell.sign(), -1);
assert_eq!(PositionSide::Long.opposite(), PositionSide::Short);
```

</details>

<details>
<summary>Python</summary>

```python
import openpit

side = openpit.param.Side.BUY
position_side = openpit.param.PositionSide.LONG

assert side.opposite().value == "sell"
assert side.sign() == 1
assert position_side.opposite().value == "short"
```

</details>

### Example: Create Leverage

<details>
<summary>Rust</summary>

```rust
use openpit::param::Leverage;

let from_multiplier = Leverage::from_u16(100).expect("valid leverage");
let from_float = Leverage::from_f64(100.5).expect("valid leverage");

assert_eq!(from_multiplier.value(), 100.0);
assert_eq!(from_float.value(), 100.5);
```

</details>

<details>
<summary>Python</summary>

```python
import openpit

from_multiplier = openpit.param.Leverage.from_u16(100)
from_float = openpit.param.Leverage.from_f64(100.5)

assert from_multiplier.value == 100.0
assert from_float.value == 100.5
```

</details>

## Related Pages

- [Policies](Policies): Value types used by built-in and custom policies
- [Architecture](Architecture): Public integration model
<!-- markdownlint-enable MD033 MD013 -->
