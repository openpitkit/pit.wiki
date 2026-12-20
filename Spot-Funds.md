<!-- markdownlint-disable MD010 MD033 -->
# Spot Funds

**Never let an order spend money the account does not have.** Spot Funds is
OpenPit's real-time solvency gate. A single registration turns the engine into a
hard pre-trade control that sees every order, reserves the exact funds it would
consume, and rejects - deterministically, in microseconds - anything the account
cannot actually pay for. No order can bypass it.

The behavior below assumes the defaults: `Reject` instance mode, Enforce
[funds mode](#funds-limit-mode), and no [short limit](#short-limit).
On its first run, only the
[part of a buy that covers a short](#short-sale-proceeds) can pass without
the cash it costs. In pre-trade, a review rule keeps its mode in any instance;
a `Reject` rule in a review instance becomes a mark of the instance's mode.
Evaluation failures remain rejects in every mode. See [Review Mode](Review-Mode)
for classification, [Already-Held Rerun](#already-held-rerun) for review handling
and [Account Blocking](Account-Blocking) for blocks returned by review instances.

It is the control most teams adopt first, because it eliminates the single most
expensive class of trading incident: the over-spend. Oversells, double-spends,
and "phantom buying power" simply cannot happen when every working order is
backed by funds that were verified and set aside before the order ever left the
building.

## Why It Matters

- **Funds are set aside before an order is accepted.**
  With the defaults, a buy's first run needs the cash it costs except for its
  [short-covering part](#short-sale-proceeds), and a sell needs the holding
  unless a [short limit](#short-limit) permits otherwise.
  A market buy by quantity [filled above its lock price](#holdings-lifecycle)
  takes the difference from `available`, even below zero.
- **Penny-accurate accounting.** A per-`(account, asset)` ledger tracks
  spendable, reserved, and incoming funds across the full order lifecycle, with
  exact-decimal arithmetic - no floating-point drift.
- **Built for the hot path.** A pure in-memory control with no I/O on the
  critical path: solvency checks run inline with order submission at trading
  latency.
- **Reconcilable.** Every balance change emits a signed delta and the resulting
  absolute, so your books stay provably in step with the engine's.
- **Spot, [long-only by default](#short-limit), no leverage.** A deliberately
  conservative model: an account spends only what it owns. The right control
  for cash trading desks, custody-backed venues, and any flow where credit
  risk is not on the table.

## What It Can Do

- **Solvency gating on every order** - buys are gated against the settlement
  asset, sells against the underlying asset.
- **Two ways to size an order** - by **quantity** (units of the instrument) or
  by **volume** (a notional magnitude in the settlement currency, which the side
  and the price sign turn into an outflow or an inflow). See
  [Order Sizing](#order-sizing).
- **Limit and market orders** - priced orders out of the box; market orders
  priced live from a [market-data](Market-Data) feed with a configurable
  worst-case slippage cushion.
- **Configurable market-order pricing** - price from the quote mark or from the
  top of book (`ask` for buys, `bid` for sells), with per-instrument slippage
  overrides that can be further narrowed to a specific account or
  [account group](Account-Groups); a market buy sized by quantity reserves at
  no less than the same quote's ask, when present.
- **Full holdings lifecycle** - reserve on accept, consume on every fill, and
  release the reservation remainder the caller supplies on the order's final
  report.
- **Average entry price and position PnL** - tracked independently for each
  `(account, asset)` holdings slot and published with that asset.
- **Account PnL** - one engine-computed accumulator per account, published
  without an asset dimension. Account currency denominates that accumulator but
  is not part of its identity.
- **Self-computed PnL kill switch** - with realized bounds, optionally block an
  account when its account-wide PnL breaches a `Reject` bound or becomes
  halted. Every barrier carries a currency. An account-specific currency
  mismatch blocks its account; group/global mismatches are skipped. Without an
  effective currency, the first in-scope barrier in the account -> group ->
  global cascade applies. See
  [Self-Computed PnL Kill Switch](#self-computed-pnl-kill-switch) and
  [Unrealized and Total PnL Bounds](#unrealized-and-total-pnl-bounds).
- **Position limits** - optionally cap how far an order may push an account's
  worst-case position in an asset, long or short, working orders included;
  each limit carries a rule mode. See
  [Position Limit](#position-limit). A separate [short limit](#short-limit)
  can permit a sale beyond inventory without disabling the cash check.
- **Negative and zero explicit prices** - negative prices are handled,
  including the rare cases where a sell *reserves* settlement instead of
  acquiring it. An ordinary Buy or Sell volume order at an explicit zero price
  is rejected with `OrderValueCalculationFailed`. Drop copy alone accepts it
  and records empty reservation and incoming legs plus a zero lock price. See
  [Order Sizing](#order-sizing).
- **Explicit commit / rollback** - reservations are two-phase, so a failed
  downstream submission never leaks held funds.
- **Manager-driven balances** - seed and adjust funds through the auditable
  [account-adjustment](Account-Adjustments) pipeline; the policy never invents
  funds.
- **Venue-side shortfall modelling** - manager-set `held` adjustments may go
  negative to reflect funds encumbered outside the engine.
- **Binding parity** - the policy's behavior is defined once, in the core, so
  it does not vary by how the SDK is consumed.

## What It Controls

For each `(account, asset)` pair the policy maintains a holdings slot with three
independent buckets:

- `available`: spendable funds not committed to any working order.
- `held`: funds reserved against working orders, no longer spendable.
- `incoming`: expected future inflow that has not yet settled into `available`.

A buy reserves settlement-asset funds; a sell reserves the underlying asset. The
amount a new order may commit is bounded by `available` net of any manager-set
`held` shortfall. When the required amount is not present, the order is rejected
with `InsufficientFunds` and no state changes under the default Enforce mode;
under TrackOnly it is reserved anyway and `available` goes negative (see
[Funds Limit Mode](#funds-limit-mode)); the review modes produce a review mark
instead of rejecting the shortfall.

The `incoming` bucket is populated both by orders and by account adjustments.
When an order is reserved, the acquiring leg's expected inflow is recorded as
`incoming` in parallel with the outflow leg's `held` reservation: a buy records
the base asset quantity it will receive as `incoming`; a priced sell records the
settlement proceeds it will receive as `incoming`. This projection never adds to
buying power. It gates an order through a configured
[position limit](#position-limit), and, for an instrument settling in another
asset, it shrinks the open short that a buy can cover without a funds check
([Short-Sale Proceeds](#short-sale-proceeds)). As the order fills or cancels,
`incoming` is reduced to match; it converges to zero once the order is fully
settled.

Alongside the three buckets the policy derives an **average entry price** and a
running **position PnL** for each `(account, asset)` holdings slot on a
weighted-average-cost basis. The average price is set as a position is opened
or added to, and PnL is booked when it is reduced or closed. A settlement leg, a
fee and released short-sale proceeds move a position too
([Cash and Fee Movements](#cash-and-fee-movements)). Position PnL is
published with the asset it belongs to and never participates directly in the
realized-bound kill switch. See
[Unrealized and Total PnL Bounds](#unrealized-and-total-pnl-bounds) for the
additional axes that can evaluate position PnL.

Separately, Spot Funds maintains one **account PnL** accumulator per account.
It aggregates the account-level contributions produced by reconciled fills and
fees and is published without an asset. This account-wide value is the only PnL
state evaluated by the Spot Funds realized-bound kill switch. See
[Unrealized and Total PnL Bounds](#unrealized-and-total-pnl-bounds) for the
additional axes. An account that has never recorded a realized contribution
has no account-PnL state yet; opening and same-direction fills without a
non-zero fee leave that state unset, unless their payment reduces a position in
the settlement asset or the traded asset is the
[account currency](#trades-of-the-account-currency).

The account currency is optional account metadata managed through
`engine.accounts()`. Its effective value resolves through the explicit account
currency, the account's current group, `DEFAULT_ACCOUNT_GROUP`, then no
currency. The currency denominates every calculation. For PnL barriers it
validates an account barrier, whose mismatch is a configuration fault that
blocks the account, and filters group and global fallbacks, whose mismatches are
skipped. A known-currency account with no account barrier and no matching
fallback has no bounds control, but its PnL keeps accumulating and publishing.
Bounds are never FX-converted - see
[Configuring Barriers](#configuring-barriers). The currency is not an
account-PnL key: the account keeps exactly one accumulator whatever its
currency is.

**Warning:** direct currency writes on an account or account group are
caller-guaranteed exclusive in every mode, including full sync. Before an
active account's effective currency changes, the caller explicitly clears and
zeros the account. This also covers group moves, group currency, global/default
currency and retirement clearing an explicit account currency. The SDK does not
validate activity, reset, convert or recalculate state. These writes are
unchecked and re-evaluate nothing. Stored PnL and cost basis accumulated under
a different effective currency lose their meaning; the SDK guarantees nothing
about them and does not convert, detect, or report the change. Barrier
selection itself stays deterministic: the cascade is re-resolved with the new
effective currency for new operations; in-flight operations retain resolved
values. An existing block is neither
released nor re-recorded.

For an example of good practice in building a control plane on this SDK, see
[Pit Officer](http://officer.openpit.dev/).

Group membership can replace the effective account, group, or global fallback
realized PnL barrier, with or without a currency change. It can also move the
effective currency itself, when the old and the new group carry different ones.
After a successful `register_group` or `unregister_group`, the same call
resolves the effective currency on each side of the transition, compares the
barriers those two currencies select, and evaluates the current account-PnL
state whenever that effective barrier or the account barrier's currency-match
status changed: an unset ledger is implicit zero, `Halted` is a violation, and a
numeric value is compared with the new bounds. A halt or account-barrier currency
mismatch under a barrier of any mode, or a numeric breach of a `Reject` barrier,
latches the account block before the
membership call returns. If both the effective barrier and the account barrier's
currency-match status are unchanged, the call does not recheck or reblock the
account. Setting or clearing a currency directly, on the account or on a group,
never triggers this re-check; see the warning above. Membership changes do not
re-evaluate the [unrealized and total axes](#unrealized-and-total-pnl-bounds).

Position and account PnL are independent sticky states. If a required
contribution cannot be calculated, the affected state becomes `Halted` with an
explicit reason. Account PnL stays halted until an account-PnL adjustment or
the configurator replaces it with a numeric value or another halt reason.
Position PnL stays halted until a balance adjustment for that asset does the
same. A newly halted account or position publishes the halt reason once; later
outcomes omit the unchanged halt. The stored account halt still participates in
pre-trade and post-trade kill-switch checks.

A halt is fail-safe only when an effective PnL barrier resolves for the
account. With such a barrier, pre-trade checks reject an order while that
account PnL is halted. During post-trade, the report and all publishable
outcomes are applied first; the account is then blocked. With no effective
barrier, the same halt is still stored and published, but it does not reject or
block.

- If no account currency resolves, the holdings mutation still applies. The
  position ledger halts with `MissingAccountCurrency` on every fill that touches
  the position, because it stores a cost basis for each of them. The account
  line halts with the same reason where it has a contribution to denominate - a
  fill carrying a non-zero fee, or one that reduces, closes, or reverses the
  position. If owned-position arithmetic overflows before that classification,
  both PnL lines halt with `ArithmeticOverflow`, not
  `MissingAccountCurrency`. An opening or same-direction fill with no fee or an
  explicitly zero fee does not engage the account line and leaves an unset
  account ledger unset. Only position accounting halts on that fill, because it
  needs the currency to store cost basis.
- If the instrument quote equals the account currency, no FX market data is
  needed and tracking continues from the fill values directly.
- An opening or same-direction fill with no fee or an explicitly zero fee has no
  realized contribution of its own, so the account ledger needs no FX and stays
  unset. Its payment can still contribute, see
  [Cash and Fee Movements](#cash-and-fee-movements), and a trade of the account
  currency itself always does, see
  [Trades of the Account Currency](#trades-of-the-account-currency).
  Position accounting still needs FX when the quote differs from the account
  currency so it can write or update cost basis. Without that FX the fill
  applies, but position PnL halts immediately with `MissingFx`. A reducing or
  closing fill likewise needs FX whenever its realized contribution must be
  converted into the account currency.
- If the quote differs from the account currency, Spot Funds uses the
  market-data `mark` of `Instrument(quote, account_currency)`. If only the
  inverse `Instrument(account_currency, quote)` is registered, a non-zero mark
  is applied as `1 / mark`. A mark of exactly zero performs an exact zero
  conversion in either quote direction; an inverse zero is not divided or
  reciprocated. Negative marks are valid in both directions: a direct mark is a
  signed multiplier and a non-zero inverse mark uses its signed reciprocal.
  This rule is the same for prices, fees, and every other P&L component.
- Fresh and stale FX are both usable for accounting. A stale quote may surface
  as an expired-quote error that carries the stale quote, but Spot Funds still
  uses that last available quote. `MissingFx` means that no usable quote has
  ever been observed for the required conversion.
- If FX is missing - the quote is unavailable, the instrument is unknown, or
  there is no market-data handle - the holdings mutation still applies and any
  PnL state that needs that contribution emits `MissingFx` and halts. A halted
  account PnL blocks the account when a barrier resolves; without a barrier it
  remains a published non-blocking state.
- A position ledger without a cost basis halts with `MissingCostBasis` when an
  event needs that basis. `MissingInitialPnl` is the reserved lowest-priority
  catch-all when a required PnL contribution cannot be established and no more
  specific missing-input reason applies. A valid unset initial position PnL does
  not halt by itself. The account calculation independently evaluates whether it
  can derive the same economic contribution in account currency; it halts only
  when one of its own required inputs is unavailable.
- When one event makes several halt reasons applicable, the published reason is
  the most specific operator action, not the first one the evaluation hit. The
  fixed order is `ArithmeticOverflow`, `MissingAccountCurrency`,
  `MissingFx`, `MissingCostBasis`, `MissingInitialPnl`.

Account adjustments expose two PnL paths. An account-PnL operation carries
only a numeric PnL or a halt reason; it has no asset, and an adjustment that
carries one is handled as that operation alone - its asset-scoped balance,
`held`, and `incoming` fields are not applied and it publishes no per-asset
outcome. Position PnL is the optional realized-PnL state of an asset-scoped
balance operation, supplied as a numeric PnL or a halt reason. That balance
operation can correct the position PnL together with its account-currency
average entry price. Each supplied PnL state replaces only its exact state.
Spot Funds does not apply FX to manager-supplied values.

An asset-scoped adjustment without an average entry price treats the stored one
by the side of the position, the sign of `available` plus `held` before and
after that adjustment:

- Same side, larger or smaller: the average stays, and an added quantity takes
  it. Supply the average with the quantity when the added part cost something
  else. With 10 BTC at 50 000 set to 15, a sale of 5 at 60 000 books +50 000; if
  the added 5 were bought at 60 000, the right result is +33 333.
- Flat: the average is cleared.
- Other side: the average is cleared, because the entry price of the new side is
  unknown. The next reduction halts account PnL with `MissingCostBasis`. The
  adjustment itself halts nothing. The account currency is always worth one, so
  its new side gets an average of 1 instead. Until the account has an effective
  currency, the ordinary rule applies.

A position without an average stays without one: a balance that never had a cost
basis still has none, and a lost basis stays lost.

A halted position PnL in the same adjustment clears the average on any side, even
one supplied with it.

Send `balance`, `held` and the average of one asset in one adjustment. Split in
two, they can cross to the other side halfway and lose a correct average. An
adjustment that sets `balance`, `held`, the average or the position PnL reports
the resulting average. An outcome without one then means that the position has
none, so if you store averages, store what the outcome says.

## Order Sizing

An order can specify a quantity or a volume.

- **By quantity** (`TradeAmount::Quantity`) - a number of instrument units. This
  is the familiar "buy 10 AAPL" form.
- **By volume** (`TradeAmount::Volume`) - a non-negative notional magnitude in
  the settlement currency, e.g. "2000 USD worth of AAPL". It is not necessarily
  spent: the side and price sign determine which legs are outflows or inflows,
  and the policy derives the quantity and reservation legs from the price.

How each is reserved:

<!-- markdownlint-disable MD013 MD060 -->
| Side | By quantity | By volume |
|------|-------------|-----------|
| **Buy** | At a non-negative price, holds `price × quantity` of the settlement asset; at a negative price, holds nothing in settlement. | At a positive price, holds the declared volume in settlement and projects the derived underlying quantity as incoming. At a negative price, holds no settlement outflow but still projects the derived quantity as incoming. An ordinary order at an explicit zero price is rejected with `OrderValueCalculationFailed`. |
| **Sell** | Reserves `quantity` of the underlying asset. | At a positive price, reserves the derived underlying quantity and projects `price × quantity` to settlement `incoming` - the declared volume, up to the rounding of the quantity division. At a negative price, reserves that quantity and the settlement outflow produced by the negative price. An ordinary order at an explicit zero price is rejected with `OrderValueCalculationFailed`. |
<!-- markdownlint-enable MD013 MD060 -->

An ordinary volume order with an explicit price derives quantity as
`volume / abs(price)`. A negative price therefore produces the same quantity
magnitude as its positive counterpart, while its sign still determines which
settlement leg is an outflow. An explicit zero price is rejected with
`OrderValueCalculationFailed` before reservation for both Buy and Sell. Drop
copy is the sole exception: a historical volume order carrying its own zero
price derives `Quantity::ZERO`, records empty reservation and incoming legs,
and records a zero lock price.

**Pricing a market order.** Spot Funds derives the lock price from market
data. For a buy sized by quantity, it uses the higher of the configured
source's price with slippage and the same quote's ask, when present; buys by
volume and sells keep the slippage-adjusted source price. When the policy
has a market-data bundle but cannot derive a price,
it rejects the order before reserving funds. `MarkPriceUnavailable` covers
an unregistered instrument, an absent or stale quote, or a quote missing
the required field. `OrderValueCalculationFailed` covers a nonpositive
price before or after slippage. In [limit-only mode](#limit-only-mode-default)
the policy rejects market orders with `UnsupportedOrderType`. Drop copy
requires a historical price. A missing price produces `MissingRequiredField`
(see [Funds Limit Mode](#funds-limit-mode)).

**Buys by volume.** At a positive price, Spot Funds holds the declared
volume and projects `volume / lock price` units of `incoming`. Fills and the
final report reduce the hold by the money actually spent and by the unspent
budget, so settlement `held` returns to exactly zero. The quantity projection
uses the engine's decimal division; in rare cases the subtraction of two
rounded projections can leave a residue such as
`0.0000000000000000000000000001` in `incoming`. Check the resulting balances
when [reconciling](Balance-Reconciliation) the account.

**A venue can fill more units than the reservation projected.** For a
230 USD market buy at a mark of 200 with 1500 bps of slippage, the lock
price is 230. Spot Funds holds 230 USD and projects one unit. If the venue
spends the full 230 USD at 200, it fills 1.15 units. The engine consumes the
230 USD actually spent from `held` and drains the one projected unit from
`incoming`; the position receives all 1.15 units. `held` and `incoming` end at
zero. While such an order is open, it keeps its unspent budget held: after
spending 115 USD at 200 it still holds 115 USD, because the venue may spend
the rest at any price up to the lock.

## Holdings Lifecycle

The policy moves funds between buckets across the order lifecycle:

1. **Reserve** - a new reservation moves the outflow amount from `available` to
   `held`, and simultaneously records the expected inflow as `incoming` on the
   acquiring leg. A buy of 10 units at a price of 200:
   - settlement (USD): `available` drops by 2000, `held` rises by 2000.
   - base (AAPL): `incoming` rises by 10.
2. **Fill** - an execution report consumes the filled portion from `held`
   (outflow leg) and credits the acquired asset to `available` (inflow leg).
   Simultaneously, the acquiring leg's `incoming` is reduced by the filled
   quantity. A full fill of the example order:
   - settlement (USD): a fill at 200 consumes 2000 from `held` and leaves
     `available` unchanged; a cheaper fill returns the difference there.
   - base (AAPL): `available` credited with 10; `incoming` reduced by 10.
3. **Cancel / partial** - every execution report carries
   `reserved_amount_before`, like the lock: the order's still-unconsumed
   reservation in the order's own unit, as it stood immediately before this
   report. The caller calculates it from its own order record; it is not the
   venue-reported remaining order quantity (FIX `LeavesQty`).
   - An order sized by quantity supplies
     `Quantity(max(0, ordered quantity - quantities of earlier fills))`.
   - An order sized by volume supplies
     `Volume(max(0, budget - sum of |price × quantity| of earlier fills))`.
   - A report without a fill supplies the whole open remainder.

   The engine derives the remainder after the report and releases it only on a
   report that marks the order final. For an order sized by quantity at a
   non-negative lock price, a buy releases lock price × remainder from
   settlement `held` back to `available` and reduces base `incoming` by the
   remainder; a sell releases the remainder from base `held` back to
   `available` and reduces settlement `incoming` by lock price × remainder. At
   a negative lock price, a buy only reduces base `incoming`; a sell also
   releases |lock price| × remainder from settlement `held` back to
   `available`, leaving settlement `incoming` unchanged (see
   [Order Sizing](#order-sizing)). An intermediate partial fill reconciles only
   what it filled and releases nothing. A cancel after filling 4 of 10 units
   supplies `Quantity(6)`:
   - settlement (USD): 6 × 200 = 1200 released from `held` back to `available`.
   - base (AAPL): `incoming` reduced by 6 (the unfilled remainder).

   An order sized by volume releases what its reservation holds for the unspent
   budget. A buy of 1000 USD by volume at a lock price of 100 holds 1000 USD and
   projects 10 AAPL. A partial fill of 6 AAPL at 90 supplies `Volume(1000)`,
   spends 540 USD and keeps 460 USD held; a cancel then supplies `Volume(460)`:
   - settlement (USD): 460 released from `held` back to `available`.
   - base (AAPL): `incoming` reduced by 4.6 (460 / 100).

   The engine trusts this value: an overstated amount on a final report can
   release reservation that belongs to another order on the same asset, and an
   understated one leaves this order's own reservation held.

A fill or a release never takes `held` or `incoming` below zero: each drains
at most what the field holds. What a fill consumes from `held` depends on the
order's unit:

- A quantity order consumes the filled quantity at the lock price, whatever it
  reported in `reserved_amount_before`. The slot is shared by every open order
  on the asset, so a fill beyond the order's own reservation, or a fill of an
  order the engine never reserved, can take the excess from other orders'
  shares. Two sales reserving 10 each leave `held` 20; an 11-unit fill of one
  of them leaves `held` 9 against the other sale's open 10.
- A volume order consumes what the reservation of its reported budget held
  before the fill minus what it holds for the budget left after it - never
  more than the reservation of the reported budget, even when the fill spends
  more than that budget.

A quantity buy of 10 at a lock price of 100 that fills 10 at 110 consumes 1000
USD from `held` and pays the other 100 USD from `available`. A fill the slot
never projected leaves `incoming` at zero. The position
`available + held` still moves by exactly what was filled. A sell of 10 that
the engine never reserved, filled from an empty slot, leaves `available` at -10
and `held` at 0.

Each step emits its outcome entries in a fixed order. A reservation emits one
entry per leg as it applies them: a buy settlement then underlying, a sell
underlying then settlement. An execution report emits one entry per asset it
moved: underlying, settlement, then any other asset. Both legs of an instrument
that settles in its own underlying asset share that entry, and further entries
of a report for the same asset carry only
[short-sale proceeds](#short-sale-proceeds). A leg that moves none of
`available`, `held` and `incoming` is a clean no-op - no holdings slot is
created and no entry is emitted for it - so consume the entries a result
actually carries rather than expecting one per instrument leg. A fill the engine
never reserved moves only `available` and still emits its entries.

For an order cleared to send, `commit` the reservation once the order is
accepted downstream, or `rollback` if submission fails. For a reviewed order,
commit immediately and keep the order unsent as described in
[Review With Hold](Review-Mode#review-with-hold).

> **The lock price is mandatory for reconciliation.** The fill and cancel steps
> above do not re-price from a live quote - they reconcile against the exact
> price the order was *reserved* at, carried in the order's
> [pre-trade lock](Pre-Trade-Lock). You **must** persist the order's lock and
> attach it to every execution report through the final report. For an
> already-held rerun, prepare the lock as described in
> [Review With Hold](Review-Mode#review-with-hold). An execution report for a
> **buy or a sell** without its lock price blocks the account with
> `MissingRequiredField`. This also governs restart recovery - see
> [Pre-Trade Lock → Surviving a Restart](Pre-Trade-Lock#surviving-a-restart).

## Already-Held Rerun

Spot Funds reads `already_held` from the pre-trade context. In Rust, enable
the reader with `EngineBuilder::with_order_review()`. The flag is false
without it. An unreadable flag rejects with `MissingRequiredField`.

With the flag set, drop-copy price validation and the P&L barrier run as
usual, before the reservation checks. Spot Funds checks funds under the
configured funds limit mode, the position limit, and exact arithmetic
against the current balance with this order's own hold temporarily given
back. The reservation check writes no hold, registers no rollback, and emits
no account adjustment or lock price.

For a limit order, those reservation checks give the same verdict as the
first run on the same pre-order state with the same settings. Review marks
are returned as in the first run - a breached review-mode P&L bound,
position limit, or funds control - with no hold, lock price, or account
adjustment. For a market order, Spot Funds prices the hold it gives back using
the current price. A price move since the first run changes the amount given
back, including a move of the ask for a quantity buy. The first hold and its
lock price stay unchanged: approval holds nothing anew. The rerun can refuse
for funds or a position limit, or pass with a first hold smaller than the
current cost, for example when another order holds enough
in that currency. In Enforce mode, negative available cash can refuse the
rerun even without a price move, but the short-covering part of a buy is
exempt; a pure cover or a buy whose remaining part still fits can pass.

On approval, rerun the order from the start with `confirmed` set, adding
`already_held` only if Spot Funds kept its own hold in the committed review. If
the order ends before that rerun is committed, release the hold by sending the
final cancel report described in
[Review With Hold](Review-Mode#review-with-hold). After a `ReviewWithoutHold`
mark or a mark from a Spot Funds instance registered in a review mode on a
first run, Spot Funds kept no hold: use `confirmed` alone, and there is no
hold to release. A review of an already-held rerun changes no Spot Funds
hold: whatever its marks, the hold the first review kept stays. On approval,
rerun with `confirmed` and `already_held` again; if the order ends without a
committed approval rerun, release that hold with a final cancel report
carrying the open reserved amount and the first run's Spot Funds lock
prices (the first run's lock when Spot Funds is the only policy that locks
prices).

## Seeding Balances

The policy never invents funds. Initial balances are loaded exclusively through
the [account adjustment](Account-Adjustments) pipeline. A missing holdings slot
starts at zero. In Enforce mode, buying for cash requires funding, and selling
beyond inventory requires a [short limit](#short-limit). In TrackOnly mode
the funds check allows a negative `available` balance.
Under a [review funds limit mode](#funds-limit-mode), a shortfall produces a
review mark instead.

Use an absolute balance adjustment to establish a starting balance and a delta
adjustment to move it. Manager-initiated `held` adjustments are allowed to go
negative to model a venue-side shortfall: a negative `held` is added to
`available` to give net spendable, so a `held` of -2000 against an `available`
of 2000 leaves nothing spendable. A positive `held` is ordinary reserved money
and does not add to what a new order may commit. An adjustment is the only way
stored `held` or `incoming` becomes negative. For the effect on checks,
including [already-held reruns](#already-held-rerun), see
[Position Limit](#position-limit).

An adjustment may carry its own `balance`, `held`, and `incoming` bounds. Each
field is applied first and then checked against the bounds that arrived with it;
the bounds are inclusive, so landing exactly on one is accepted, and a field
outside them rejects the adjustment with `AccountAdjustmentBoundsExceeded`
before any of it is kept.

An asset-scoped adjustment returns a per-asset outcome carrying both the applied
`delta` and the resulting `absolute` value for each field it set. Persisting
those deltas is how an embedding keeps its own books in step with the engine -
see [Balance Reconciliation](Balance-Reconciliation). An adjustment that sets
none of `balance`, short-sale proceeds, average entry price, realized PnL,
`held`, or `incoming` is a clean no-op and returns no outcome at all.

## Limit-Only Mode (Default)

By default the policy operates in limit-only mode: every order must carry a
`price`. An order without a price is a market order, and in limit-only mode it is
rejected with `UnsupportedOrderType`. This is the right default when the
embedding only submits priced orders.

<details><summary>Go</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_wiki_test.go -->
```go
// Limit-only spot funds: register first in the policy list.
engine, err := openpit.NewEngineBuilder().
    FullSync().
    Builtin(policies.BuildSpotFunds()).
    Build()
if err != nil {
    panic(err)
}
defer engine.Stop()

accountID := param.NewAccountIDFromUint64(99224416)

// Seed 10000 USD of available funds through the account-adjustment pipeline.
usd, _ := param.NewAsset("USD")
total, _ := param.NewPositionSizeFromString("10000")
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
    panic(err)
}
seedResult, err := engine.ApplyAccountAdjustment(accountID, []model.AccountAdjustment{seed})
if err != nil {
    panic(err)
}
if seedResult.BatchError.IsSet() {
    panic("unexpected rejects")
}

// Buy 10 AAPL @ 200 holds 2000 USD; available drops to 8000.
order := model.NewOrder()
op := order.EnsureOperationView()
aapl, _ := param.NewAsset("AAPL")
op.SetInstrument(param.NewInstrument(aapl, usd))
op.SetAccountID(accountID)
op.SetSide(param.SideBuy)
qty, _ := param.NewQuantityFromString("10")
price, _ := param.NewPriceFromString("200")
op.SetTradeAmount(param.NewQuantityTradeAmount(qty))
op.SetPrice(price)

reservation, execRejects, err := engine.ExecutePreTrade(order)
if err != nil {
    panic(err)
}
if execRejects != nil {
    panic("unexpected pre-trade rejects")
}
reservation.CommitAndClose()
```

</details>

<details><summary>Python</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_wiki.py -->
```python
import openpit
import openpit.pretrade.policies

# Limit-only spot funds: register first in the policy list.
engine = (
    openpit.Engine.builder()
    .no_sync()
    .builtin(openpit.pretrade.policies.build_spot_funds())
    .build()
)

account_id = openpit.param.AccountId.from_int(99224416)

# Seed 10000 USD of available funds through the account-adjustment pipeline.
seed = openpit.AccountAdjustment(
    operation=openpit.AccountAdjustmentBalanceOperation(asset="USD"),
    amount=openpit.AccountAdjustmentAmount(
        balance=openpit.param.AdjustmentAmount.absolute(
            openpit.param.PositionSize(10000)
        )
    ),
)
seed_result = engine.apply_account_adjustment(
    account_id=account_id, adjustments=[seed]
)
assert seed_result.ok

# Buy 10 AAPL @ 200 holds 2000 USD; available drops to 8000.
order = openpit.Order(
    operation=openpit.OrderOperation(
        instrument=openpit.Instrument("AAPL", "USD"),
        account_id=account_id,
        side=openpit.param.Side.BUY,
        trade_amount=openpit.param.TradeAmount.quantity("10"),
        price=openpit.param.Price("200"),
    ),
)
result = engine.execute_pre_trade(order=order)
assert result.ok
result.reservation.commit()
```

</details>

<details><summary>JavaScript</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/examples_wiki.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { type AccountAdjustmentInit, type OrderInit } from "@openpit/engine/model";
import { AdjustmentAmount, TradeAmount } from "@openpit/engine/param";
import { buildSpotFunds } from "@openpit/engine/pretrade/policies";

// Limit-only spot funds: register first in the policy list.
const engine = Engine.builder().builtin(buildSpotFunds()).build();

const accountId = 99224416;

// Seed 10000 USD of available funds through the account-adjustment
// pipeline.
const seed: AccountAdjustmentInit = {
  operation: { asset: "USD" },
  amount: { balance: AdjustmentAmount.absolute("10000") },
};
const seedResult = engine.applyAccountAdjustment(accountId, [seed]);
if (!seedResult.ok) {
  throw new Error("unexpected rejects");
}

// Buy 10 AAPL @ 200 holds 2000 USD; available drops to 8000.
const order: OrderInit = {
  operation: {
    underlyingAsset: "AAPL",
    settlementAsset: "USD",
    accountId,
    side: "BUY",
    tradeAmount: TradeAmount.quantity("10"),
    price: "200",
  },
};
const result = engine.executePreTrade(order);
if (!result.ok) {
  throw new Error("unexpected post-trade rejects");
}
const reservation = result.reservation;
if (reservation === undefined) {
  throw new Error("accepted execute result is missing its reservation");
}
reservation.commit();
```

</details>

<details><summary>C++</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/spot_funds_test.cpp -->
```cpp
#include <cassert>

namespace policies = openpit::pretrade::policies;
namespace aa = openpit::accountadjustment;
using openpit::param::AccountId;
using openpit::param::AdjustmentAmount;
using openpit::param::PositionSize;
using openpit::param::Price;
using openpit::param::Quantity;

// Limit-only spot funds: register first in the policy list.
openpit::EngineBuilder builder(openpit::SyncPolicy::None);
policies::SpotFundsPolicy{}.AddTo(builder);
openpit::Engine engine = builder.Build();

const AccountId accountId = AccountId::FromUint64(99224416);

// Seed 10000 USD of available funds through the account-adjustment pipeline.
aa::AccountAdjustment seed;
aa::BalanceOperation balanceOp;
balanceOp.asset = ::openpit::param::Asset("USD");
seed.operation = aa::Operation::OfBalance(std::move(balanceOp));
aa::Amount seedAmount;
seedAmount.balance =
    AdjustmentAmount::Absolute(PositionSize::FromString("10000"));
seed.amount = std::move(seedAmount);

const openpit::AdjustmentResult seedResult = engine.ApplyAccountAdjustment(
    accountId, std::vector<aa::AccountAdjustment>{seed});
assert(seedResult.Passed());

// Buy 10 AAPL @ 200 holds 2000 USD; available drops to 8000.
openpit::model::Order order = openpit::model::Order::Limit(
    openpit::model::Instrument(::openpit::param::Asset("AAPL"),
                               ::openpit::param::Asset("USD")),
    accountId, openpit::model::Side::Buy,
    openpit::model::TradeAmount::OfQuantity(Quantity::FromString("10")),
    Price::FromString("200"));

openpit::pretrade::ExecuteResult result = engine.ExecutePreTrade(order);
if (result.Passed()) {
  result.reservation->Commit();
}
```

</details>

<details><summary>Rust</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_wiki.rs -->
```rust
use openpit::param::{
    AccountId, AdjustmentAmount, Asset, PositionSize, Price, Quantity, Side, TradeAmount,
};
use openpit::pretrade::policies::{SpotFundsPolicy, SpotFundsSettings};
use openpit::{
    AccountAdjustmentAmount, AccountAdjustmentBalanceOperation, AccountAdjustmentBounds,
    Engine, FullSync, Instrument, OrderOperation, SpotFundsMarketData, SpotFundsPricingSource,
    WithAccountAdjustmentAmount, WithAccountAdjustmentBalanceOperation,
    WithAccountAdjustmentBounds, WithExecutionReportFillDetails, WithExecutionReportOperation,
};

// Report and account-adjustment shapes composed from public SDK wrappers.
type SpotReport = WithExecutionReportOperation<WithExecutionReportFillDetails<()>>;
type SpotAdjustment = WithAccountAdjustmentAmount<
    WithAccountAdjustmentBounds<
        WithAccountAdjustmentBalanceOperation<openpit::AccountAdjustmentAmount>,
    >,
>;

let builder = Engine::builder::<OrderOperation, SpotReport, SpotAdjustment>().full_sync();
// Limit-only mode: no market-data bundle.
let policy = SpotFundsPolicy::<FullSync, FullSync>::new(
    SpotFundsSettings::new(0, SpotFundsPricingSource::Mark, [])?,
    None::<SpotFundsMarketData<FullSync>>,
    builder.storage_builder(),
);
let engine = builder.pre_trade(policy).build()?;

let account = AccountId::from_u64(99224416);

// Seed 10000 USD of available funds through the account-adjustment
// pipeline.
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
        balance: Some(AdjustmentAmount::Absolute(PositionSize::from_str("10000")?)),
        held: None,
        incoming: None,
    },
};
engine.apply_account_adjustment(account, &[seed])?;

// Buy 10 AAPL @ 200 holds 2000 USD; available drops to 8000.
let order = OrderOperation {
    instrument: Instrument::new(Asset::new("AAPL")?, Asset::new("USD")?),
    account_id: account,
    side: Side::Buy,
    trade_amount: TradeAmount::Quantity(Quantity::from_str("10")?),
    price: Some(Price::from_str("200")?),
};
engine.execute_pre_trade(order)?.commit();
```

</details>

## Market Orders

To accept market orders (orders without a `price`), give the policy a market-data
bundle. The bundle prices each market order from a live
[market-data service](Market-Data-Pricing) and applies a worst-case slippage
cushion so the held amount is conservative.

The bundle has three parameters:

- **global slippage** in basis points: the buffer applied to the base price
  when computing the worst-case commitment. Before the ask floor, a buy
  prices at `quote × (1 + bps)` and a sell at `quote × (1 - bps)`, where
  `quote` is the base price and `bps` is the basis-point fraction. Thus
  1500 bps adds 15% to a buy's base price. Slippage must not exceed
  10000 bps (100%); a larger one is a configuration error, at
  construction and at runtime alike, and leaves the prior value unchanged. Note
  that exactly 10000 bps prices every market sell at zero, which is rejected
  with `OrderValueCalculationFailed`.
- **pricing source** selects the base price, the raw quote field: `Mark`
  (default) selects `mark`; `BookTop` selects `ask` for a buy and `bid` for a
  sell. `BookTop` does not fall back to mark - a market buy with no `ask` is
  rejected with `MarkPriceUnavailable`. A buy sized by quantity reserves at
  the higher of the slippage-adjusted source price and the same quote's ask,
  when present.
  The source's base price must still exist and be positive, whatever the ask
  is. With no ask, or one no higher than the computed price, pricing is
  unchanged; buys by volume and sells use the computed price as-is.
- **instrument overrides**: per-instrument slippage that replaces the global for
  a specific registered instrument. An override can be further scoped to a
  specific account or [account group](Account-Groups); resolution order is
  account - group - instrument - global. Every override is range-checked like
  the global value, and one that carries no slippage is ignored so the cascade
  falls through to the next tier.

A market order that fails the funds check is rejected with `InsufficientFunds`
under Enforce; a [review funds limit mode](#funds-limit-mode) produces a review
mark instead, exactly like a priced order.

A quantity buy holds its whole cost at that same price, including the
[part exempt from the funds check](#short-sale-proceeds). A high ask does
not refuse that cover for funds, but a position limit on the settlement
asset can still refuse it. A feed's stub ask outside the session is a price
a market buy can execute at: with `Mark` pricing, mark 100, 15% slippage,
ask 199,999.99, short 10, 50,000 free and no other open orders, a buy of 10
is accepted, holds 1,999,999.90 and leaves -1,949,999.90 available.
The [negative-cash restrictions](#short-sale-proceeds) apply while that
currency's available cash is negative; a deposit can end the shortfall.
Such an ask makes an ordinary quantity buy unaffordable; use a limit order
to bound the price.

The market-data publisher supplies each quote's source age. If it observed a
mark 20 ms before publishing it, it passes a 20 ms age; with a finite effective
TTL, that time has already consumed part of the quote's freshness budget before
spot funds reads it.

<details><summary>Go</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_wiki_test.go -->
```go
// Obtain the market-data builder from the engine builder so the sync mode
// is derived automatically.
eb := openpit.NewEngineBuilder().FullSync()
// A shared market-data service feeds the policy's market-order pricing.
marketData, err := eb.MarketData(marketdata.InfiniteTTL()).Build()
if err != nil {
    panic(err)
}
defer marketData.Close()

aapl, _ := param.NewAsset("AAPL")
usd, _ := param.NewAsset("USD")
instrument := param.NewInstrument(aapl, usd)

aaplID, err := marketData.Register(instrument)
if err != nil {
    panic(err)
}
mark, _ := param.NewPriceFromString("200")
if err := marketData.Push(
    aaplID,
    marketdata.NewQuote().WithMark(mark),
    0,
); err != nil {
    panic(err)
}

// Spot funds with market orders enabled at 1500 bps worst-case slippage,
// priced from the quote mark.
engine, err := eb.
    Builtin(
        policies.BuildSpotFunds().
            WithMarketOrders(marketData, 1500).
            PricingSource(policies.SpotFundsPricingSourceMark),
    ).
    Build()
if err != nil {
    panic(err)
}
defer engine.Stop()

accountID := param.NewAccountIDFromUint64(99224416)
total, _ := param.NewPositionSizeFromString("10000")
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
    panic(err)
}
seedResult, err := engine.ApplyAccountAdjustment(
    accountID, []model.AccountAdjustment{seed},
)
if err != nil {
    panic(err)
}
if seedResult.BatchError.IsSet() {
    panic("unexpected adjustment reject")
}

// Market buy (no price): priced at mark 200 + 15% = 230 per unit worst case.
order := model.NewOrder()
op := order.EnsureOperationView()
op.SetInstrument(instrument)
op.SetAccountID(accountID)
op.SetSide(param.SideBuy)
qty, _ := param.NewQuantityFromString("5")
op.SetTradeAmount(param.NewQuantityTradeAmount(qty))

reservation, execRejects, err := engine.ExecutePreTrade(order)
if err != nil {
    panic(err)
}
if execRejects != nil {
    panic("unexpected pre-trade rejects")
}
reservation.CommitAndClose()
```

</details>

<details><summary>Python</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_wiki.py -->
```python
from datetime import timedelta

import openpit
import openpit.marketdata
import openpit.pretrade.policies

builder = openpit.Engine.builder().no_sync()

# A shared market-data service feeds the policy's market-order pricing.
market_data = builder.market_data(openpit.marketdata.QuoteTtl.infinite()).build()
aapl = openpit.Instrument("AAPL", "USD")
aapl_id = market_data.register(aapl)
market_data.push(
    aapl_id,
    openpit.marketdata.Quote(mark="200"),
    timedelta(),
)

# Spot funds with market orders enabled at 1500 bps worst-case slippage.
engine = (
    builder.builtin(
        openpit.pretrade.policies.build_spot_funds().market_data(
            market_data,
            global_slippage_bps=1500,
            pricing_source=openpit.pretrade.policies.SpotFundsPricingSource.MARK,
        )
    ).build()
)

account_id = openpit.param.AccountId.from_int(99224416)
seed = openpit.AccountAdjustment(
    operation=openpit.AccountAdjustmentBalanceOperation(asset="USD"),
    amount=openpit.AccountAdjustmentAmount(
        balance=openpit.param.AdjustmentAmount.absolute(
            openpit.param.PositionSize(10000)
        )
    ),
)
engine.apply_account_adjustment(account_id=account_id, adjustments=[seed])

# Market buy (no price): priced at mark 200 + 15% = 230 per unit worst case.
order = openpit.Order(
    operation=openpit.OrderOperation(
        instrument=aapl,
        account_id=account_id,
        side=openpit.param.Side.BUY,
        trade_amount=openpit.param.TradeAmount.quantity("5"),
        price=None,
    ),
)
result = engine.execute_pre_trade(order=order)
assert result.ok
result.reservation.commit()
```

</details>

<details><summary>JavaScript</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/examples_wiki.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { Quote, QuoteTtl } from "@openpit/engine/marketdata";
import { type AccountAdjustmentInit, type OrderInit } from "@openpit/engine/model";
import {
  AdjustmentAmount,
  Instrument,
  TradeAmount,
} from "@openpit/engine/param";
import { buildSpotFunds } from "@openpit/engine/pretrade/policies";

const builder = Engine.builder();

// A shared market-data service feeds the policy's market-order pricing.
const marketData = builder.marketData(QuoteTtl.infinite()).build();
const aapl = new Instrument("AAPL", "USD");
const aaplId = marketData.register(aapl);
marketData.push(aaplId, new Quote({ mark: "200" }), 0);

// Spot funds with market orders enabled at 1500 bps worst-case slippage,
// priced from the quote mark.
const engine = builder
  .builtin(buildSpotFunds().marketData(marketData, 1500, "Mark", undefined))
  .build();

const accountId = 99224416;
const seed: AccountAdjustmentInit = {
  operation: { asset: "USD" },
  amount: { balance: AdjustmentAmount.absolute("10000") },
};
engine.applyAccountAdjustment(accountId, [seed]);

// Market buy (no price): priced at mark 200 + 15% = 230 per unit worst
// case.
const order: OrderInit = {
  operation: {
    underlyingAsset: "AAPL",
    settlementAsset: "USD",
    accountId,
    side: "BUY",
    tradeAmount: TradeAmount.quantity("5"),
  },
};
const result = engine.executePreTrade(order);
if (!result.ok) {
  throw new Error("unexpected post-trade rejects");
}
const reservation = result.reservation;
if (reservation === undefined) {
  throw new Error("accepted execute result is missing its reservation");
}
reservation.commit();
```

</details>

<details><summary>C++</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/spot_funds_test.cpp -->
```cpp
#include <cassert>
#include <chrono>
#include <stdexcept>

namespace md = openpit::marketdata;
namespace policies = openpit::pretrade::policies;
namespace aa = openpit::accountadjustment;
using openpit::param::AccountId;
using openpit::param::AdjustmentAmount;
using openpit::param::PositionSize;
using openpit::param::Price;
using openpit::param::Quantity;

// The engine builder fixes the sync mode; the market-data service is built to
// match so the policy can read live quotes for market-order pricing.
openpit::EngineBuilder builder(openpit::SyncPolicy::None);

// A shared market-data service feeds the policy's market-order pricing. It must
// outlive the engine, which prices each market order from its live quotes.
md::Service marketData =
    md::Builder::FromEngineSyncPolicy(md::QuoteTtl::Infinite(),
                                      openpit::SyncPolicy::None)
        .Build();
const openpit::model::Instrument aapl(::openpit::param::Asset("AAPL"),
                                      ::openpit::param::Asset("USD"));
const md::RegisterResult registration = marketData.Register(aapl);
assert(registration.status == md::RegisterStatus::Ok);
assert(registration.instrumentId.has_value());
const md::InstrumentId aaplId = registration.instrumentId.value();
if (marketData.Push(aaplId, md::Quote().WithMark(Price::FromString("200")),
                    std::chrono::nanoseconds::zero()) !=
    md::RegisterStatus::Ok) {
  throw std::runtime_error("quote publication failed");
}

// Spot funds with market orders enabled at 1500 bps worst-case slippage,
// priced from the quote mark.
policies::SpotFundsPolicy{}
    .WithMarketOrders(marketData, 1500)
    .PricingSource(policies::SpotFundsPricingSource::Mark)
    .AddTo(builder);
openpit::Engine engine = builder.Build();

const AccountId accountId = AccountId::FromUint64(99224416);
aa::AccountAdjustment seed;
aa::BalanceOperation balanceOp;
balanceOp.asset = ::openpit::param::Asset("USD");
seed.operation = aa::Operation::OfBalance(std::move(balanceOp));
aa::Amount seedAmount;
seedAmount.balance =
    AdjustmentAmount::Absolute(PositionSize::FromString("10000"));
seed.amount = std::move(seedAmount);

const auto seedResult = engine.ApplyAccountAdjustment(
    accountId, std::vector<aa::AccountAdjustment>{seed});
if (!seedResult.Passed()) {
  throw std::runtime_error("balance adjustment rejected");
}

// Market buy (no price): priced at mark 200 + 15% = 230 per unit worst case.
openpit::model::Order order = openpit::model::Order::Market(
    aapl, accountId, openpit::model::Side::Buy,
    openpit::model::TradeAmount::OfQuantity(Quantity::FromString("5")));

openpit::pretrade::ExecuteResult result = engine.ExecutePreTrade(order);
if (result.Passed()) {
  result.reservation->Commit();
}
```

</details>

<details><summary>Rust</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_wiki.rs -->
```rust
use std::sync::Arc;

use openpit::param::{
    AccountId, AdjustmentAmount, Asset, PositionSize, Price, Quantity, Side, TradeAmount,
};
use openpit::pretrade::policies::{SpotFundsPolicy, SpotFundsSettings};
use openpit::{
    AccountAdjustmentAmount, AccountAdjustmentBalanceOperation, AccountAdjustmentBounds,
    Engine, FullSync, Instrument, OrderOperation, Quote, QuoteTtl, SpotFundsMarketData,
    SpotFundsPricingSource, WithAccountAdjustmentAmount, WithAccountAdjustmentBalanceOperation,
    WithAccountAdjustmentBounds, WithExecutionReportFillDetails, WithExecutionReportOperation,
};

type SpotReport = WithExecutionReportOperation<WithExecutionReportFillDetails<()>>;
type SpotAdjustment = WithAccountAdjustmentAmount<
    WithAccountAdjustmentBounds<
        WithAccountAdjustmentBalanceOperation<openpit::AccountAdjustmentAmount>,
    >,
>;

let builder = Engine::builder::<OrderOperation, SpotReport, SpotAdjustment>().full_sync();

// A shared market-data service feeds the policy's market-order pricing.
let market_data = builder.market_data(QuoteTtl::Infinite).build();
let aapl = Instrument::new(Asset::new("AAPL")?, Asset::new("USD")?);
let aapl_id = market_data.register(aapl.clone())?;
market_data.push(
    aapl_id,
    Quote::new().with_mark(Price::from_str("200")?),
    std::time::Duration::ZERO,
)?;

// Worst-case slippage of 1500 bps, priced from the quote mark.
let settings = SpotFundsSettings::new(1500, SpotFundsPricingSource::Mark, [])?;
let bundle = SpotFundsMarketData::new(Arc::clone(&market_data));
let policy = SpotFundsPolicy::<FullSync, FullSync>::new(
    settings,
    Some(bundle),
    builder.storage_builder(),
);
let engine = builder.pre_trade(policy).build()?;

let account = AccountId::from_u64(99224416);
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
        balance: Some(AdjustmentAmount::Absolute(PositionSize::from_str("10000")?)),
        held: None,
        incoming: None,
    },
};
engine.apply_account_adjustment(account, &[seed])?;

// Market buy (no price): priced at mark 200 + 15% = 230 per unit worst
// case.
let order = OrderOperation {
    instrument: aapl,
    account_id: account,
    side: Side::Buy,
    trade_amount: TradeAmount::Quantity(Quantity::from_str("5")?),
    price: None,
};
engine.execute_pre_trade(order)?.commit();
```

</details>

## Funds Limit Mode

By default the policy operates in **Enforce** mode: a reservation that would
exceed spendable funds is rejected with `InsufficientFunds` before
any state changes. A [short limit](#short-limit) replaces this check only on
the underlying leg of a sale. Switching to **TrackOnly** disables the funds
gate. Every order
passes the solvency check - the reservation is recorded as normal, `held`
grows, and `available` may go negative. The account is never blocked for
insufficiency; arithmetic overflow is still an error.

TrackOnly is useful for observation windows (recording what *would* have been
rejected without rejecting it), for desks where a settlement layer handles
shortfalls externally, or as a staged rollout before enforcement is enabled.

The other two modes request review on a shortfall:

- **ReviewWithHold** records the full reservation as under TrackOnly, allowing
  `available` to go negative, and produces a pre-trade review mark with code
  `InsufficientFunds` and mode `ReviewWithHold`. When the review outcome keeps
  the reservation, committing it retains the hold. A final cancel execution
  report with the first run's lock releases it; see
  [Review With Hold](Review-Mode#review-with-hold) for the outcome and lifecycle
  rules.
- **ReviewWithoutHold** produces a pre-trade review mark with code
  `InsufficientFunds` and mode `ReviewWithoutHold`. The short leg and later
  reservation legs write nothing; remaining checks still run on the would-be
  balances. The engine rolls back every earlier mutation of an order marked
  without hold, so nothing is held for that run (a hold kept by an earlier
  review stays; see [Already-Held Rerun](#already-held-rerun)).

A funds shortfall under either review mode neither rejects the order nor
blocks the account. With sufficient funds, both behave as Enforce and produce
no funds review mark. On a confirmed rerun, both behave as TrackOnly: the
reservation is recorded, `available` may go negative, and no funds review mark
is produced. With `already_held`, Spot Funds adds no hold; see
[Already-Held Rerun](#already-held-rerun). Arithmetic overflow rejects in every
mode. Dry run reports the same verdict and marks as live without changing
state. Spot Funds reports at most one mark per mode per run across funds
checks, P&L barriers, and position limits together.

The review values are exposed as follows:

<!-- markdownlint-disable MD013 MD060 -->
| Binding | With hold | Without hold |
|------|-------|------|
| Rust | `SpotFundsLimitMode::ReviewWithHold` | `SpotFundsLimitMode::ReviewWithoutHold` |
| C | `OPENPIT_PRETRADE_POLICIES_SPOT_FUNDS_LIMIT_MODE_REVIEW_WITH_HOLD` (`2`) | `OPENPIT_PRETRADE_POLICIES_SPOT_FUNDS_LIMIT_MODE_REVIEW_WITHOUT_HOLD` (`3`) |
| Go | `policies.SpotFundsLimitModeReviewWithHold` | `policies.SpotFundsLimitModeReviewWithoutHold` |
| C++ | `SpotFundsLimitMode::ReviewWithHold` | `SpotFundsLimitMode::ReviewWithoutHold` |
| Python | `SpotFundsLimitMode.REVIEW_WITH_HOLD` | `SpotFundsLimitMode.REVIEW_WITHOUT_HOLD` |
| JavaScript | `SpotFundsLimitMode.ReviewWithHold` (`"ReviewWithHold"`) | `SpotFundsLimitMode.ReviewWithoutHold` (`"ReviewWithoutHold"`) |
<!-- markdownlint-enable MD013 MD060 -->

C's `OpenPitPretradePoliciesSpotFundsLimitMode` uses `0` for Enforce and `1`
for TrackOnly; a value above `3` is a validation error.

Drop copy always uses TrackOnly for Spot Funds, regardless of the configured
global, group, or account mode. The completed order is recorded even when it
makes `available` negative; `InsufficientFunds` does not reject it. A halted
account PnL does not stop it either: where a pre-trade request would be
rejected, drop copy records the order and reports the account as blocked
instead, so the historical event lands and the account is still flagged. This
does not authorize live repricing of a historical market order. If the order
does not carry its own price, Spot Funds rejects it with `MissingRequiredField`
instead of using the current mark. Apply then compensates the collected
mutations and returns those rejects instead of a drop-copy operation.

### Cascade

The mode is resolved at reservation time through three tiers, from lowest to
highest precedence. Each tier accepts any of the four modes:

<!-- markdownlint-disable MD013 MD060 -->
| Tier | Scope | Overrides |
|------|-------|-----------|
| Global | Every account | - |
| Account group | All accounts in the group | Global |
| Account | The specific account | Global and group |
<!-- markdownlint-enable MD013 MD060 -->

Setting a tier to `None` clears the override so the cascade falls through to
the next tier. All three tiers are configurable at runtime through the
`Configurator` - see
[Dynamic Policy Reconfiguration - Spot Funds: Limit Mode](Dynamic-Policy-Reconfiguration#spot-funds-global-limit-mode)
for code examples.

## Position Limit

A position limit caps an account's worst-case position in one asset on the side
each order moves it toward. Each `(account, asset, rule mode)` key has a
non-negative quantity `L`. The projection starts from the slot's recorded
`available + held` and adds the order's own net effect on the asset. Working
orders count through what they reserved:

- An order that raises the position is checked on the long side, with the
  slot's open `incoming` added, and breaches the limit when that projection
  goes above `L`.
- An order that lowers the position is checked on the short side, with the
  slot's open `held` subtracted, and breaches the limit when that projection
  goes below `-L`.

The bound is inclusive and exact-decimal, and only the side the order moves
toward is checked - the limit is not a symmetric bound on the position. A zero
limit is breached by every order whose projection would move past zero in the
direction it moves. A position already beyond `L`, for example after the limit
was lowered, can still be reduced while that projection stays within the
limit. A working market order counts with the amounts reserved when it was
accepted; a later quote does not revalue it.

The limit applies to every leg of an order whose asset carries one - the
underlying and the settlement asset alike. For an instrument whose underlying
equals its settlement asset, the order's net effect on that asset is judged
once. A position the policy has never seen is zero. The projection reads the
holdings slot as recorded, so an account adjustment that rewrites `held` or
`incoming` is authoritative for the next check.

Execution reports never make `held` or `incoming` negative. A negative value
comes from an account adjustment or from an already-held rerun giving back
more of this order's hold than the slot still holds. This can happen even
at an unchanged price after another order's larger fill drains part of the
reservation. The policy cannot tell how much belongs to working orders.
Until the value is zero or above, the projection of that side is undefined:
an order moving the position toward it breaches every configured limit,
each in its own mode, with
`PositionLimitExceeded` and the reason `position projection undefined`. Orders
moving the other way are checked as usual. For example, `available` 1 and
`held` -1 with a short limit of 10 reject a sell of 10. Taken at face value,
sells of 10 and then 1 would both pass: the open sell of 10 absorbs the
residual, and once both fill the position is -11. A higher price on a rerun
can likewise make the rebuilt `held` negative and refuse a buy under a
settlement-asset position limit, even when the numeric limit is large.
That limit also applies to a buy covering a short, using its whole settlement
outflow.

The limit does not close these gaps:

- An adjustment that lowers `held` or `incoming` below what working orders
  reserved, but not below zero, loosens the limit without the policy noticing.
  With a sell of 5 working, an adjustment of `held` to 2 lets a further sell of
  4 through beyond the limit. Not making such an adjustment is the caller's
  obligation.
- A fill larger than its own order's reservation drains the excess from the
  reservations of other working orders in the same slot, so until those orders
  close the projection under-counts them by that excess. A volume buy is sized
  at the reservation price, so a fill at a better price can also end above `L`.
- Short-sale proceeds return to available cash when a fill covers the short, and
  the projection does not see them, so the currency they are held in can end
  above `L`.

A `Reject` limit and a review limit can coexist on the same `(account, asset)`;
each is evaluated independently. A `Reject` limit's breach rejects the order
with `PositionLimitExceeded` at `order` scope. A review limit's breach produces
a review mark with that code and the limit's mode. Neither breach blocks the
account. The mark's mode decides the reservation behavior; see
[Review Mode](Review-Mode) for that behavior and the confirmation flow. Spot
Funds reports at most one mark per mode per run, across position limits and
P&L barriers together with [funds checks](#funds-limit-mode).

A projection that cannot be computed exactly within the decimal range rejects
with `ArithmeticOverflow` at `order` scope in every mode, and its details name
the stage and the cause. The funds check on an asset runs before its position
check, so an Enforce-mode funds shortfall rejects with `InsufficientFunds`
before the position check; a review funds shortfall collects a mark and
continues. Dry run reports
the same rejects and marks without changing state. Drop copy, account
adjustments, and execution reports are never gated by the limit.

No binding's builder takes a limit; Rust can also call
`SpotFundsSettings::set_position_limit(account_id, asset, mode, limit)` before
`SpotFundsPolicy::new`. On a running engine, pin, replace, or clear a limit per
`(account, asset, mode)` through the configurator. Clearing one mode leaves
the other modes untouched. A change applies from the next order and does not
re-evaluate open reservations - see
[Dynamic Policy Reconfiguration - Spot Funds: Position Limit](Dynamic-Policy-Reconfiguration#spot-funds-position-limit).

## Short Limit

Set a non-negative quantity `S` for one account, underlying asset, and rule
mode to allow sales down to a projected position of `-S`. For example, with
zero shares and a reject limit of 10, a sale of 10 shares can reserve all ten.
Another sale of one share fails with `PositionLimitExceeded`. Filling four
and cancelling the other six leaves a position of -4 and room to sell six.

This limit replaces the inventory check on the sale. The settlement leg
still follows the funds mode, including any cash due on a negative-price
sale. A short limit on cash does not fund purchases. The engine does not
check borrow availability, calculate margin or liquidate positions.

### Short-Sale Proceeds

The proceeds of the part of a sale that takes the position below zero are not
free funds. The engine holds them apart, per asset and settlement currency,
until the short is covered or closed. Selling 10 shares at 100 from a position
of 4 credits 400 to available cash and holds 600 for the short of 6.

A buy needs no available cash for the part of the open short that the asset's
`incoming`, including projections from open buys, does not already cover;
the rest goes through the ordinary funds check. Its fill releases the share
of the held proceeds that matches the covered
quantity: covering 3 of 6 shares releases half, and the last cover releases
whatever is left. The difference between the cover's cost and the released share
settles in available cash. A cheaper cover leaves the gain there; a dearer one
takes the shortfall from it, even below zero. A cover settling in another
currency is paid from that currency's cash, while the held proceeds are released
in their own currency.

An asset can also be short while it serves as a settlement or fee currency.
Being paid in it for a trade in another asset covers the short like a buy does:
short 1 ETH with 2000 USD held, selling owned BTC for 0.4 ETH releases 800 USD.
Any other inflow - a fee rebate, proceeds released in that currency, a trade
whose instrument settles in its own underlying - releases nothing while the
asset stays short, and everything once it does not. Paying in the asset, or a
fee in it, deepens the short and leaves the held proceeds as they are. After a
fill, proceeds are held only for assets that are short.

Held proceeds remember their cost: what they were worth in the account currency
when they were received. If their currency moves before the cover, the difference
is a gain or a loss of the short that earned them, and it
[counts in PnL](#held-short-sale-proceeds). A sale adds its proceeds at the rate
of the report, and a release takes the same share of the cost as of the amount.
Without a quote or an account currency at the sale, the cost of everything held
in that currency becomes unknown.

While available cash in a settlement currency is negative, a new short sale
settling in it fails with `ShortSaleRestriction` in the order's funds mode:
rejected in Enforce, marked in the review modes and allowed in TrackOnly.
Ordinary buys in that currency that cost money and do not cover a short fail
the funds check as usual, including approvals under Enforce. A sale of an
instrument that settles in its own underlying asset adds no held proceeds and
never fails with `ShortSaleRestriction`, and a buy of one goes through the
ordinary funds check even when it covers a short.

Every change of the held proceeds is reported on the shorted asset's outcome
entry as `short proceeds`: the currency, a signed `delta`, an `absolute` amount
and the `cost basis` of that amount in the account currency. The cost is absent
when it is unknown or nothing is held. One report can change the proceeds of
several assets, each on its own entry. When one operation changes an asset's
proceeds in several currencies, the first currency rides on the asset's entry
and each further one on an extra entry for the same asset that carries only this
field. A balance [account adjustment](Account-Adjustments) on the shorted asset
corrects the held proceeds in one currency, as an absolute value or a delta. Its
optional `cost basis` is the cost of the whole resulting amount. Without it, the
cost changes in proportion to the amount, and proceeds that appear from nothing
have an unknown cost. Proceeds in the account currency are an exception: they
always cost their own amount, whatever the record states. A record is rejected
when the result would be negative or would leave proceeds held for an asset that
is not short. Under `FullSync` a fill can release proceeds that a batch added.
If the batch is then rejected and the proceeds still held do not cover what it
takes back, the account is blocked, and the block details name the asset, the
currency and the missing amount. An account that is already blocked keeps its
cause, with this text added to the details. Account retirement refuses while
proceeds are held.

The [position projection](#position-limit) counts working sales. Where both
limits apply, the smaller depth wins for that rule mode. The position limit
still applies on the long side. Modes are independent. In TrackOnly a
configured short limit still applies. Zero forbids a new short in reject
mode. Clearing every short limit for the asset restores its ordinary funds
check, so in Enforce a sale beyond inventory fails with `InsufficientFunds`.

See [runtime configuration](Dynamic-Policy-Reconfiguration#spot-funds-short-limit)
for the calls in each language.

## Rule Mode by Binding

Position limits, short limits and P&L barriers accept `Reject`,
`ReviewWithHold`, and
`ReviewWithoutHold`. See [Review Mode](Review-Mode#rule-modes) for each
binding's constants and the case-sensitive Python and JavaScript strings.

- Rust requires a `mode: RuleMode` field in a P&L barrier and an explicit
  `mode: RuleMode` argument for a position limit. The enum admits only the
  three modes above.
- Go uses a P&L barrier's `Mode reject.RuleMode` field and an explicit
  `mode reject.RuleMode` argument for a position limit. Zero means `Reject`.
  An unknown mode returns a build error from the policy builder or a
  validation `configure.Error` from runtime configuration.
- The C ABI uses a P&L barrier DTO's `mode` field and an explicit
  `OpenPitPretradeRuleMode mode` argument for a position limit. Both accept
  `0` or `1` for `Reject`, `2` for `ReviewWithHold`, and `3` for
  `ReviewWithoutHold`; zero-initializing the field selects `Reject`. An
  unknown value fails the builder through `OpenPitOutError` or runtime
  configuration through a validation `OpenPitConfigureError`, with nothing
  applied.
- C++ defaults a P&L barrier's `mode` member to
  `openpit::reject::RuleMode::Reject` and requires an explicit
  `reject::RuleMode mode` argument for a position limit. A mode cast from
  zero also selects `Reject`. An unknown mode throws `openpit::Error` from
  the policy builder or validation `openpit::ConfigureError` from runtime
  configuration.
- Python's keyword-only `SpotFundsPnlBoundsBarrier.mode` and
  `SpotFundsPositionLimitEntry.mode` fields are annotated `RuleMode | None`
  and default to `None`. Construction stores a `RuleMode`, normalizing
  omitted or `None` to `RuleMode.REJECT`. An invalid mode raises `ValueError`.
- JavaScript uses an optional trailing `mode` constructor argument for
  `SpotFundsPnlBoundsBarrier` and an optional `mode` entry field for
  `SpotFundsPositionLimitEntry`. Omitted, `undefined`, or `null` means
  `Reject`; a non-string throws `TypeError`, and an unknown string throws
  `RangeError`.

## Self-Computed PnL Kill Switch

Spot Funds can also gate an account on its own **realized PnL**, computed by the
engine from the fills it already reconciles. Execution-report PnL is not an
authority: ordinary contributions are computed from reconciled fills and fees.
Explicit account-PnL corrections remain authoritative state replacements. When
an effective `Reject`-mode barrier is configured and the account-wide PnL moves
outside its bound, the engine blocks that account exactly like
a `Reject`-mode barrier of the standalone
[PnlBoundsKillSwitchPolicy](Policies#pnlboundskillswitchpolicy), but with the
funds ledger, FX handling, and fee accounting that Spot Funds already owns.
A halted state blocks the account under an effective barrier of any rule mode.
See
[Two Ways to Watch PnL](#two-ways-to-watch-pnl) for how the two controls differ.

The realized PnL bounds watch the **account**: each account has exactly one
realized PnL state, and the effective barrier watches only that state. These
bounds have no position, asset, or settlement dimension. Additional
[unrealized and total PnL bounds](#unrealized-and-total-pnl-bounds) can also
watch positions. A barrier does carry a **currency** - for the account tier it
validates the barrier instead of selecting it, and for the group and global
fallbacks it filters which barrier is reached; either way it never changes what
the barrier watches.

### Configuring Barriers

A barrier carries a mandatory `currency`, a rule `mode`, and an optional
`lower bound` (a loss limit, typically negative), an optional `upper bound`
(a profit-taking limit, typically positive), or both.
At least one bound must be set; a barrier with neither is a configuration error.
Bounds are inclusive: equality with a configured
lower or upper bound is accepted; only values below the lower bound or above
the upper bound breach. Barriers resolve per order and per candidate account
during a configuration call through a three-tier cascade, most specific wins
independently for each mode:

<!-- markdownlint-disable MD013 MD060 -->
| Tier | Scope | Overrides |
|------|-------|-----------|
| Global | Every account | - |
| Account group | Every account in the group | Global |
| Account | The specific account | Global and group |
<!-- markdownlint-enable MD013 MD060 -->

The key is the tier, its account-group or account ID where applicable, the PnL
axis, and the rule mode. Currency is an attribute, not part of that key. A
`Reject` barrier and a review barrier can coexist on the same account; each
resolves and is evaluated independently. The global tier is a list with at most
one barrier per mode for each axis. A repeated key and mode in any tier list is
a configuration error: the whole call fails before any settings apply. Rust
reports `DuplicatePnlGlobalBarrier`, `DuplicatePnlAccountGroupBarrier`, or
`DuplicatePnlAccountBarrier` through `SpotFundsConfigError` as appropriate.

See [Rule Mode by Binding](#rule-mode-by-binding) for the mode field,
accepted values, defaults, and invalid-value errors in each binding.
Account-group and account entries carry the mode in their nested `barrier`.

**Review-mode barriers.** A pre-trade numeric breach produces a review mark
with code `PnlKillSwitchTriggered` and the barrier's mode, without blocking the
account. The mark's mode decides the reservation behavior; see
[Review Mode](Review-Mode) for that behavior and the confirmation flow. Spot
Funds reports at most one mark per mode per run. Post-trade, barrier retunes,
account-PnL adjustments and force-sets, and group membership changes record no
block for a review barrier's numeric breach. Halted PnL and an account-tier
currency mismatch still reject and block
in any rule mode. Drop copy reports no marks; dry run reports marks without
changing state.

When an account has a known [effective currency](#what-it-controls), that
currency handles the account tier differently from fallback tiers. An account
barrier always belongs to that account: if its currency differs, the mismatch
immediately triggers `PnlKillSwitchTriggered` and the cascade does not continue.
Account-group and global barriers with a different currency are **skipped**. If
there is no account barrier and neither fallback carries the account's
currency, no barrier is effective, so the account has no PnL control: bounds
are not evaluated, and neither a breach nor a halt blocks it. Its PnL is still
accumulated and published.

When an account has **no** effective currency, there is nothing to compare
against, so no level is skipped: the first barrier reached by the account ->
group -> global cascade is effective. The existing missing-currency behaviour
is unchanged - the PnL line halts with `MissingAccountCurrency` where it owes a
denominated value, and that halt blocks the account.

Bounds are plain numbers in the barrier's own currency and are **never
converted**. For an account with a known effective currency, the accumulator
and the selected barrier have the same denomination. Without an effective
currency, a stored numeric accumulator is compared as written, while an
operation that owes a denominated value halts the PnL line. A missing FX quote
can halt the accumulator, but it can never move a bound.

P&L control is optional: an ordinary Spot Funds policy starts with no barriers,
so it continues calculating and publishing PnL without evaluating bounds or
blocking on a halt. The dedicated P&L builder requires at least one barrier at
construction. A registered ordinary `SpotFundsPolicy` can instead receive its
first barrier at runtime. Barriers contain configuration only - a mandatory
currency, a rule mode, and at least one lower or upper bound. Account PnL is
seeded or corrected through the separate account-PnL operation.

The example below registers Spot Funds with a global loss barrier of -1000 USD
and a tighter per-account barrier, also in USD. For accounts with a known
effective currency, the global barrier controls only USD accounts where no
account barrier takes precedence; the account barrier controls its named
account and blocks it if its currency does not match. Enabling the PnL kill
switch is a distinct builder entry point that produces the same
`SpotFundsPolicy` with the same default instance name, so the barriers and
funds ledger live in one policy.

That entry point is a **preset**, not a bare constructor. Besides the barriers
it pins mark pricing with zero slippage and no overrides; a market buy sized
by quantity still reserves at no less than the quote's ask, when present.
It sets the global [funds limit mode](#funds-limit-mode) to **TrackOnly**.
Track-only mode
disables insufficient-funds rejects while the policy continues to reconcile
holdings and account PnL: a policy built this way watches PnL but does not gate
solvency, so no order is ever stopped for want of funds. To keep the funds gate
and watch PnL at the same time, build an ordinary `SpotFundsPolicy` and give
its settings the barriers instead - at construction or at runtime.

<details><summary>Go</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_wiki_test.go -->
```go
account := param.NewAccountIDFromUint64(99224416)
currency, _ := param.NewAsset("USD")
lower, _ := param.NewPnlFromString("-1000")
accountLower, _ := param.NewPnlFromString("-250")

// The PnL kill switch is a distinct spot-funds builder entry point; it
// produces the same SpotFundsPolicy, registered under the same name.
engine, err := openpit.NewEngineBuilder().
    FullSync().
    Builtin(
        policies.BuildSpotFundsPnlBoundsKillSwitch().
            GlobalBarriers(policies.SpotFundsPnlBoundsBarrier{
                Mode:       reject.RuleModeReject,
                Currency:   currency,
                LowerBound: optional.Some(lower),
            }).
            AccountBarriers(policies.SpotFundsPnlBoundsAccountBarrier{
                AccountID: account,
                Barrier: policies.SpotFundsPnlBoundsBarrier{
                    Mode:       reject.RuleModeReject,
                    Currency:   currency,
                    LowerBound: optional.Some(accountLower),
                },
            }),
    ).
    Build()
if err != nil {
    panic(err)
}
defer engine.Stop()
```

</details>

<details><summary>Python</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_wiki.py -->
```python
import openpit
import openpit.pretrade.policies

account_id = openpit.param.AccountId.from_int(99224416)

# The PnL kill switch is a distinct spot-funds builder entry point; it
# produces the same SpotFundsPolicy, registered under the same name.
engine = (
    openpit.Engine.builder()
    .no_sync()
    .builtin(
        openpit.pretrade.policies.build_spot_funds_pnl_bounds_killswitch()
        .global_barriers(
            openpit.pretrade.policies.SpotFundsPnlBoundsBarrier(
                currency=openpit.param.Asset("USD"),
                lower_bound=openpit.param.Pnl(-1000),
            ),
        )
        .account_barriers(
            openpit.pretrade.policies.SpotFundsPnlBoundsAccountBarrier(
                account_id=account_id,
                barrier=openpit.pretrade.policies.SpotFundsPnlBoundsBarrier(
                    currency=openpit.param.Asset("USD"),
                    lower_bound=openpit.param.Pnl(-250),
                ),
            ),
        )
    )
    .build()
)
```

</details>

<details><summary>JavaScript</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/configure.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import {
  buildSpotFundsPnlBoundsKillswitch,
  SpotFundsPnlBoundsAccountBarrier,
  SpotFundsPnlBoundsBarrier,
} from "@openpit/engine/pretrade/policies";

const accountId = 99_224_416n;

// The PnL kill switch is a distinct spot-funds builder entry point; it
// produces the same SpotFundsPolicy, registered under the same name.
const engine = Engine.builder()
  .builtin(
    buildSpotFundsPnlBoundsKillswitch()
      .globalBarriers([
        new SpotFundsPnlBoundsBarrier("USD", "-1000", undefined),
      ])
      .accountBarriers([
        new SpotFundsPnlBoundsAccountBarrier(
          accountId,
          new SpotFundsPnlBoundsBarrier("USD", "-250", undefined),
        ),
      ]),
  )
  .build();
```

</details>

<details><summary>C++</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/spot_funds_test.cpp -->
```cpp
namespace policies = openpit::pretrade::policies;
using openpit::param::AccountId;
using openpit::param::Pnl;

const AccountId accountId = AccountId::FromUint64(99224416);

// The PnL kill switch is a distinct spot-funds builder entry point; it
// produces the same SpotFundsPolicy, registered under the same name.
policies::SpotFundsPnlBoundsBarrier global(openpit::param::Asset("USD"));
global.lowerBound = Pnl::FromString("-1000");

policies::SpotFundsPnlBoundsBarrier accountBarrier(
    openpit::param::Asset("USD"));
accountBarrier.lowerBound = Pnl::FromString("-250");

openpit::EngineBuilder builder(openpit::SyncPolicy::None);
builder.Add(policies::SpotFundsPnlBoundsKillSwitchPolicy{}
                .GlobalBarrier(std::move(global))
                .AccountBarrier(policies::SpotFundsPnlBoundsAccountBarrier(
                    accountId, std::move(accountBarrier))));
openpit::Engine engine = builder.Build();
```

</details>

<details><summary>Rust</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_wiki.rs -->
```rust
use openpit::param::{AccountId, Asset, Pnl};
use openpit::pretrade::policies::{
    SpotFundsPnlBoundsAccountBarrier, SpotFundsPnlBoundsBarrier, SpotFundsPolicy,
};
use openpit::{
    Engine, FullSync, OrderOperation, SpotFundsMarketData, WithAccountAdjustmentAmount,
    WithAccountAdjustmentBalanceOperation, WithAccountAdjustmentBounds,
    WithExecutionReportFillDetails, WithExecutionReportOperation,
};

type SpotReport = WithExecutionReportOperation<WithExecutionReportFillDetails<()>>;
type SpotAdjustment = WithAccountAdjustmentAmount<
    WithAccountAdjustmentBounds<
        WithAccountAdjustmentBalanceOperation<openpit::AccountAdjustmentAmount>,
    >,
>;

let account = AccountId::from_u64(99224416);
let usd = Asset::new("USD")?;

// A global loss barrier of -1000, plus a tighter per-account barrier.
let global_barrier = SpotFundsPnlBoundsBarrier {
    currency: usd.clone(),
    lower_bound: Some(Pnl::from_str("-1000")?),
    upper_bound: None,
    mode: openpit::pretrade::RuleMode::Reject,
};
let account_barrier = SpotFundsPnlBoundsAccountBarrier {
    barrier: SpotFundsPnlBoundsBarrier {
        currency: usd.clone(),
        lower_bound: Some(Pnl::from_str("-250")?),
        upper_bound: None,
        mode: openpit::pretrade::RuleMode::Reject,
    },
    account_id: account,
};

// The PnL kill switch is a distinct spot-funds builder entry point; it
// produces the same SpotFundsPolicy, registered under the same name.
let builder = Engine::builder::<OrderOperation, SpotReport, SpotAdjustment>().full_sync();
let policy = SpotFundsPolicy::<FullSync, FullSync>::pnl_bounds_kill_switch(
    [global_barrier],
    [],
    [account_barrier],
    None::<SpotFundsMarketData<FullSync>>,
    builder.storage_builder(),
)?;
let engine = builder.pre_trade(policy).build()?;
```

</details>

### What Is Tracked, What Is Not

Spot Funds engages the account-PnL accumulator only when a fill reduces, closes,
or reverses a position, when its payment reduces a position in
[another asset](#cash-and-fee-movements), when it trades the
[account currency](#trades-of-the-account-currency), or when a report carries a
non-zero fee. Any other opening or same-direction fill with no fee or an
explicitly zero fee realizes nothing: it publishes no account-PnL outcome and
leaves an unset account ledger unset. A
zero-quantity fill without a non-zero fee likewise leaves the account line
untouched. If the policy cannot classify a non-zero fill because owned-position
arithmetic overflows, both PnL lines halt with `ArithmeticOverflow`; the account
line is not treated as unengaged. Whether a barrier resolves does not change
what is tracked. It adds only the bounds check and account-blocking behavior;
without one, PnL is still accumulated and emitted, but a breach or halt does
not block the account.

Position accounting and account PnL have separate engagement requirements:

- Position average entry price and position realized PnL belong to the
  `(account, asset)` holdings slot. The same slot is used when that asset is
  traded against multiple quote currencies, pays for a trade in another asset or
  carries a fee. An opening or same-direction fill needs the account currency to
  store a cost basis at all, and uses FX to denominate it when the quote differs.
  It publishes no realized PnL for the traded asset and leaves a previously unset
  position ledger unset. Trades of the
  [account currency](#trades-of-the-account-currency) differ: their average needs
  no FX, and every one of them realizes PnL, which does.
- The account contribution is calculated independently and accumulated across
  positions. Both calculations convert through the market-data `mark` when the
  instrument quote differs from the account currency, under the FX rules stated
  in [What It Controls](#what-it-controls).
- An optional **fee** on the execution report, given as a `{amount, currency}`
  pair, engages both lines when it is non-zero, whatever the fill does to the
  position: each line converts it independently, so a non-zero fee requires the
  account currency and whatever FX its own currency needs. The position line
  starts numerical tracking when its ledger is unset, including when the
  account has never held the report's underlying asset. A position ledger that
  is already halted remains halted and does not accept a partial numeric fee
  contribution. An exact zero fee is a complete no-op that contributes to
  neither line and requires nothing of either. [Fees](#fees) covers the fee's
  second, unconditional effect on the balance.

#### Cash and Fee Movements

A trade also moves assets it does not trade: the settlement leg pays or receives
one, a fee or a rebate moves another, and covering a short returns the held
proceeds. When such an asset is a position, the movement counts as a trade in it
at its current rate to the account currency. An inflow into a short closes it, an
outflow from a long sells it, and the rest opens or extends the position at that
rate.

With a USD account that is short 1 BTC at 50 000 and BTC at 55 000, selling ETH
for 3 BTC closes the short with -5 000 and leaves 2 BTC at 55 000. Selling them
at 60 000 books +10 000.

What counts as a position:

<!-- markdownlint-disable MD013 MD060 -->
| Balance before the movement | Effect |
| --- | --- |
| Has an average entry price | Average and PnL change as for a trade. |
| Zero | Opens at the current rate. |
| Non-zero, never had an average | Only the quantity changes. If the movement crosses zero, the part beyond it opens at the current rate. |
| Lost its average, for example opened while no FX was available | A reduction halts account PnL with `MissingCostBasis`. |
| Account currency without an average | Only the quantity changes. |
<!-- markdownlint-enable MD013 MD060 -->

Cash deposited without an average entry price therefore stays outside PnL, and
paying with it never halts the account. The other side of that rule: later
trade inflows into the same balance stay outside PnL as well, however small the
deposit was. To have a balance tracked, supply its average entry price with the
deposit.

All such movements of one asset in one report count as a single net movement. A
cover paid from the proceeds it releases leaves the cash position, its average
and its PnL as they were. Released proceeds are valued at the rate of the
report that releases them.

A movement that needs a rate and has none still changes the balance. The
position halts with `MissingFx`, or `MissingAccountCurrency` when the account
has no currency; account PnL halts too when the movement reduces a position.
Realized PnL and the average entry price are published on the entry of the asset
that moved, the average also when the position halts but keeps it. A fee expense
alone publishes no average. A position created this way is included in the
[unrealized and total axes](#unrealized-and-total-pnl-bounds), and its non-zero
or halted PnL blocks account retirement like any other.

Position and account PnL are calculated independently, but an account PnL must
not silently omit a required contribution. A missing contribution - including
`MissingFx` - moves the account PnL to `Halted`. The report still publishes the
account outcome for that transition. If an effective barrier exists, post-trade
processing then blocks the account; otherwise the halt remains stored but
non-blocking. Later reports omit that unchanged account outcome, while
pre-trade and post-trade checks still act on the stored halt whenever a barrier
resolves.

A halted position publishes the halt when it changes and omits an unchanged PnL
field on later outcomes. Position PnL never enters the realized-bound check;
the [additional axes](#unrealized-and-total-pnl-bounds) can watch positions.
Account PnL re-arms through its account-adjustment operation or the
configurator; position PnL re-arms only through a balance adjustment for that
asset.

#### Held Short-Sale Proceeds

While a short is open, its [held proceeds](#short-sale-proceeds) belong to the
account, and their rate to the account currency moves. Releasing them books the
released amount at the current rate minus its cost. The result goes to the
position PnL of the shorted asset and to the account PnL.

With a USD account, sell 1 ETH short for 0.05 BTC while BTC is at 50 000. The
average is 2 500 and the proceeds cost 2 500. Covering for 0.05 BTC with BTC at
60 000 books -500 on ETH itself and +500 on the proceeds, so the total is zero:
the account is back where it started.

- Proceeds in the account currency are worth their amount, whatever cost an
  adjustment states. They add nothing and need no quote.
- An unknown cost halts the PnL of the shorted position and of the account with
  `MissingCostBasis` at the release. A missing quote at that moment halts both
  with `MissingFx`.
- The proceeds of a short that stays outside PnL, a balance that never had an
  average, stay outside PnL as well. A short in the account currency always
  counts.
- The same difference is part of the short's
  [unrealized and total PnL](#unrealized-and-total-pnl-bounds) while the proceeds
  are held.

The cost lives in memory like the balance. If you store the held proceeds and
seed them after a restart, store and seed their `cost basis` too. Otherwise the
first cover of a short that counts in PnL halts account PnL when its proceeds
are in another currency than the account's.

#### Trades of the Account Currency

A unit of the account currency is worth one, so the result of buying or selling
it is known at the trade. Position and account PnL book it at once: the signed
quantity times one minus the trade price in the account currency. This holds
when the trade opens or adds, too.

With a EUR account and 100 000 EUR deposited without an average, selling
10 000 EUR/USD at the market books 0, and 1% below the market books -100 EUR.
Buying 10 000 EUR 0.7% above the market books -70 EUR immediately, not when that
money is spent.

- A missing average entry price reads as 1, also when the balance lost it. After
  the trade the balance has an average of 1, or none when it is flat. A later
  deposit without an average therefore never takes the price of an earlier
  purchase.
- Without a quote for the trade price the result is unknown: both lines halt with
  `MissingFx`, whichever way the trade goes. The quantity and the average need no
  quote and change as usual, so once you restore the PnL the next trade counts.
- An average other than 1 comes only from an adjustment. It is the entry price
  you stated, and it is realized when the money moves.

### Fees

A fee on an execution report is a structured `{amount, currency}` value and acts
on two ledgers at once. The amount is signed the way a cost is: a positive
amount debits the balance and reduces PnL, and a negative one is a rebate that
credits and increases them.

- **Fee-asset balance debit - unconditional.** The fee amount is debited from
  the account's holdings in the fee currency, whether or not a PnL barrier
  resolves. This debit surfaces as a balance leg in the returned
  outcome alongside the fill's underlying and settlement legs: as its own leg
  when the fee currency is distinct, or folded into the matching underlying or
  settlement leg when it shares that asset.
- **Realized-PnL contributions - independent calculations.** The fee reduces
  both ledgers. It is converted independently into account currency for
  position PnL and account PnL. One unavailable conversion halts only the
  ledger that requires it; no partial numeric result is retained for a halted
  ledger. If account PnL halts under any effective barrier, or breaches an
  effective `Reject`-mode bound, the account is blocked after the report is
  processed.

If the fee already uses a ledger's currency, that ledger needs no FX. The debit
against the fee-asset balance never needs FX. A zero fee is a complete PnL
no-op and cannot halt either ledger.

The fee belongs to the report, not to its fill. A report that carries a fee and
no fill - a commission correction booked on its own - goes through the same
balance debit and the same two PnL conversions, and can halt or block on the
same inputs. It moves no position and needs no lock price.

### Runtime Reconfiguration

Realized PnL barriers are runtime-tunable through the
[Configurator](Dynamic-Policy-Reconfiguration). An omitted tier is unchanged.
Every tier uses a PATCH list: omitted or null-like lists leave it unchanged,
a supplied list replaces every mode of that tier, and an empty list clears it.
A duplicate key and mode fails the whole call without applying any settings.
Clearing every tier disables realized PnL bound checks and prevents new
realized-PnL-triggered blocks, but does not stop accumulation or release
existing engine blocks. Supplying a barrier to an ordinary Spot Funds policy
enables bound checks against its live accumulator. Replacing barriers retunes
bounds only - it **never resets the accumulator**. The same configurator call
evaluates candidates bounded by the barrier tiers that changed. A global change
sweeps accounts visible in the account-PnL ledger or holdings, explicit
account-barrier targets, registered account-group membership, and accounts with
an explicit account currency. An active in-flight holdings mutation also keeps
its account in the holdings candidate set after the provisional row is
physically pruned while rollback can still restore it. Finalized pruned history
is excluded; this is not a historical seen registry. An account/group-only
change sweeps changed account targets and members of changed groups. Each
candidate is resolved through the cascade with its own effective currency. A
candidate with a known currency has no effective barrier only when it has no
account barrier and neither fallback matches that currency; it is not blocked. A
mismatching account barrier blocks its account instead of falling through to a
fallback. A candidate without an effective currency still selects the first
in-scope barrier. An unset ledger is evaluated as implicit zero without storing
or publishing a PnL outcome. An entirely unseen future account is checked
against the published barrier on its first policy access. If a candidate's state
is halted under any mode or beyond its new `Reject`-mode barrier, the Engine
records an individual account block before returning. The retune result
contains per-account outcomes - an
account plus its block - only for blocks newly recorded by that call. It is not
the current set of blocked accounts: an account already blocked for an earlier
cause is absent because the Engine preserves its first cause. Removing the last
effective barrier reports no block and does not release an existing one.
Clearing an override can expose a fallback barrier; that effective-barrier
change is evaluated normally and can record a block. A retune that only changes
a barrier's currency is an ordinary effective-barrier change: a mismatching
account barrier blocks its account with `PnlKillSwitchTriggered`, while account
barriers that match are evaluated. Known-currency accounts that a group or
global barrier no longer matches lose that fallback control without being
unblocked. Accounts without an effective currency remain under the first
in-scope barrier and are evaluated when that barrier changes. Successful
account-group registration and removal follow the same immediate rule when they
change the account's effective barrier or its account barrier's currency-match
status, whether or not the membership also moves its effective currency. The
membership call evaluates the current state, including implicit zero and
`Halted`, and records a block before returning. An unchanged effective barrier
and unchanged account-barrier currency-match status do not cause another
evaluation or block attempt. Setting or clearing a currency is not part of this
contract: it is written blindly and re-checks nothing.

To move the accumulator itself - for example to reconcile against an external
ledger after a restart - use the dedicated force-set call, which replaces the
live state for one account with either a numeric PnL or an explicit halt reason.
It has no asset argument. An accepted force-set call returns a configuration
result whose `account_blocks` list contains the block reported by the policy
when the assigned state halts under any effective barrier or breaches an
effective `Reject`-mode bound. Those entries are
bare blocks rather than the per-account outcomes a retune returns: the call
already names its account, so the entries do not repeat it. A numeric
assignment beyond an effective `Reject`-mode bound is applied first and reports
`PnlKillSwitchTriggered`; a review barrier's numeric breach reports no block.
A `Halted` assignment under an effective barrier of any mode
reports the same block. The Engine attempts to latch that block before the call
returns. If the account already had an individual block, its first stored cause
remains unchanged, but the result still contains the policy-reported block.
The Engine processes that block request before the successful correction call
returns, so the next pre-trade check sees the newly latched or pre-existing
engine-level account block. Without an effective barrier, the halt remains
stored and the list is empty. A force-set can move the account into a blocked
state but never out of one; only an explicit [admin unblock](Account-Blocking)
clears a latched block.

The global list is expressed as follows:

- **Rust**: `settings.set_pnl_global_barriers(barriers)` inside the configure
  closure; omitting the setter leaves it unchanged and `[]` clears it.
  Construction uses `pnl_bounds_kill_switch(global_barriers, ..)` or
  `with_pnl_barriers(global_barriers, ..)`.
- **Go**: builder `GlobalBarriers(...)`; runtime
  `SpotFundsPnlBoundsKillSwitch(name, globalBarriers, groups, accounts)` takes
  a slice. `nil` leaves a tier unchanged; a non-nil empty slice clears it.
- **Python**: builder `global_barriers(*barriers)`; runtime keyword
  `global_barriers=[...]`. Omitted or `None` leaves it unchanged; `[]` clears it.
- **JavaScript**: builder `globalBarriers(iterable)`; runtime option
  `globalBarriers`. Omitted, `undefined`, or `null` leaves it unchanged;
  `[]` clears it. An unknown key, such as `globalBarrier`, throws `TypeError`
  and applies nothing.
- **C++**: builder `GlobalBarrier(b)` appends to the global list. Runtime takes
  `std::optional<std::vector<SpotFundsPnlBoundsBarrier>>`; `std::nullopt`
  leaves it unchanged and an engaged empty vector clears it.
- **C**: the builder takes `global` and `global_len`. Runtime also takes
  `has_global`: false leaves the tier unchanged; true replaces it, with
  `global_len == 0` clearing it.

The examples below start with a global lower bound of `-1000` in USD, and the
retune keeps that currency. Neither account has an effective currency of its
own, so the barrier applies to both by scope. They first store
`-600` for one account, which is inside that bound. Tightening the bound to
`-500` immediately returns one outcome naming that stored account and carrying
its block. Force-setting a second account to `-600` then returns a bare block
under the current bound.

<details><summary>Go</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_wiki_test.go -->
```go
retunedAccount := param.NewAccountIDFromUint64(99224416)
forcedAccount := param.NewAccountIDFromUint64(99224417)
currency, _ := param.NewAsset("USD")
newLower, _ := param.NewPnlFromString("-500")
outside, _ := param.NewPnlFromString("-600")
globalBarrier := policies.SpotFundsPnlBoundsBarrier{
    Mode:       reject.RuleModeReject,
    Currency:   currency,
    LowerBound: optional.Some(newLower),
}

// Seed live PnL inside the current -1000 barrier.
seed, err := engine.Configure().SetSpotFundsAccountPnl(
    policies.SpotFundsPolicyName,
    retunedAccount,
    model.NewPnlState(outside),
)
if err != nil {
    panic(err)
}
if len(seed.AccountBlocks) != 0 {
    panic("expected the initial force-set to stay within the old barrier")
}

// Tightening the barrier checks the known account and records the block now.
retune, err := engine.Configure().SpotFundsPnlBoundsKillSwitch(
    policies.SpotFundsPolicyName,
    []policies.SpotFundsPnlBoundsBarrier{globalBarrier},
    nil,
    nil,
)
if err != nil {
    panic(err)
}
if len(retune.AccountBlocks) != 1 {
    panic("expected the tightened barrier to block the stored account PnL")
}
if retune.AccountBlocks[0].AccountID != retunedAccount {
    panic("expected the retune outcome to identify the stored account")
}

// A force-set beyond the current barrier also returns its recorded block.
forced, err := engine.Configure().SetSpotFundsAccountPnl(
    policies.SpotFundsPolicyName,
    forcedAccount,
    model.NewPnlState(outside),
)
if err != nil {
    panic(err)
}
if len(forced.AccountBlocks) != 1 {
    panic("expected the force-set to trip the PnL barrier")
}
```

</details>

<details><summary>Python</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_wiki.py -->
```python
import openpit
import openpit.pretrade.policies

retuned_account = openpit.param.AccountId.from_int(99224416)
forced_account = openpit.param.AccountId.from_int(99224417)

# Seed live PnL inside the current -1000 barrier.
seed = engine.configure().set_spot_funds_account_pnl(
    openpit.pretrade.policies.SpotFundsPnlBoundsKillswitchBuilder.NAME,
    account=retuned_account,
    state=openpit.param.Pnl(-600),
)
assert not seed.account_blocks

# Tightening the barrier checks the known account and records the block now.
retune = engine.configure().spot_funds_pnl_bounds_killswitch(
    openpit.pretrade.policies.SpotFundsPnlBoundsKillswitchBuilder.NAME,
    global_barriers=[
        openpit.pretrade.policies.SpotFundsPnlBoundsBarrier(
            currency=openpit.param.Asset("USD"),
            lower_bound=openpit.param.Pnl(-500),
        )
    ],
)
assert len(retune.account_blocks) == 1
assert retune.account_blocks[0].account_id == retuned_account

# A force-set beyond the current barrier also returns its recorded block.
forced = engine.configure().set_spot_funds_account_pnl(
    openpit.pretrade.policies.SpotFundsPnlBoundsKillswitchBuilder.NAME,
    account=forced_account,
    state=openpit.param.Pnl(-600),
)
assert len(forced.account_blocks) == 1
```

</details>

<details><summary>JavaScript</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/configure.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import {
  buildSpotFundsPnlBoundsKillswitch,
  SpotFundsPnlBoundsBarrier,
  SpotFundsPnlBoundsKillswitchBuilder,
} from "@openpit/engine/pretrade/policies";

const retunedAccount = 99_224_416n;
const forcedAccount = 99_224_417n;
const engine = Engine.builder()
  .builtin(
    buildSpotFundsPnlBoundsKillswitch().globalBarriers([
      new SpotFundsPnlBoundsBarrier("USD", "-1000", undefined),
    ]),
  )
  .build();

// Seed live PnL inside the current -1000 barrier.
const seed = engine.configure().setSpotFundsAccountPnl(
  SpotFundsPnlBoundsKillswitchBuilder.NAME,
  {
    account: retunedAccount,
    state: "-600",
  },
);
if (seed.accountBlocks.length !== 0) {
  throw new Error(
    "expected the initial force-set to stay within the old barrier",
  );
}

// Tightening the barrier checks the known account and records the block
// now.
const retune = engine.configure().spotFundsPnlBoundsKillswitch(
  SpotFundsPnlBoundsKillswitchBuilder.NAME,
  {
    globalBarriers: [
      new SpotFundsPnlBoundsBarrier("USD", "-500", undefined),
    ],
  },
);
if (retune.accountBlocks.length !== 1) {
  throw new Error(
    "expected the tightened barrier to block stored account PnL",
  );
}
if (retune.accountBlocks[0]!.accountId.value !== retunedAccount) {
  throw new Error("expected the retune outcome to identify the stored account");
}

// A force-set beyond the current barrier also returns its recorded block.
const forced = engine.configure().setSpotFundsAccountPnl(
  SpotFundsPnlBoundsKillswitchBuilder.NAME,
  {
    account: forcedAccount,
    state: "-600",
  },
);
if (forced.accountBlocks.length !== 1) {
  throw new Error("expected the force-set to trip the PnL barrier");
}
```

</details>

<details><summary>C++</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/spot_funds_test.cpp -->
```cpp
namespace policies = openpit::pretrade::policies;
using openpit::param::AccountId;
using openpit::param::Pnl;

const AccountId retunedAccount = AccountId::FromUint64(99224416);
const AccountId forcedAccount = AccountId::FromUint64(99224417);

// Seed live PnL inside the current -1000 barrier.
const auto seed = engine.Configure().SetSpotFundsAccountPnl(
    policies::SpotFundsPolicyName, retunedAccount, Pnl::FromString("-600"));
assert(seed.accountBlocks.empty());

// Tightening the barrier checks the known account and records the block now.
policies::SpotFundsPnlBoundsBarrier global(openpit::param::Asset("USD"));
global.lowerBound = Pnl::FromString("-500");
const auto retune = engine.Configure().SpotFundsPnlBoundsKillSwitch(
    policies::SpotFundsPolicyName,
    std::vector<policies::SpotFundsPnlBoundsBarrier>{std::move(global)});
assert(retune.accountBlocks.size() == 1);
assert(retune.accountBlocks[0].accountId == retunedAccount);

// A force-set beyond the current barrier also returns its recorded block.
const auto forced = engine.Configure().SetSpotFundsAccountPnl(
    policies::SpotFundsPolicyName, forcedAccount, Pnl::FromString("-600"));
assert(forced.accountBlocks.size() == 1);
```

</details>

<details><summary>Rust</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_wiki.rs -->
```rust
use openpit::param::{AccountId, Asset, Pnl};
use openpit::pretrade::policies::{
    SpotFundsConfigError, SpotFundsPnlBoundsBarrier, SpotFundsPolicy,
};
use openpit::FullSync;

let retuned_account = AccountId::from_u64(99224416);
let forced_account = AccountId::from_u64(99224417);
let usd = Asset::new("USD")?;
let name = SpotFundsPolicy::<FullSync, FullSync>::NAME;
let new_lower = Pnl::from_str("-500")?;
let outside = Pnl::from_str("-600")?;

// Seed live PnL inside the current -1000 barrier.
let seed = engine.configure().set_spot_funds_account_pnl(
    name,
    retuned_account,
    openpit::PnlState::Value(outside),
)?;
assert!(seed.account_blocks.is_empty());

// Tightening the barrier checks the known account and records the block
// now.
let retune = engine
    .configure()
    .spot_funds::<SpotFundsConfigError>(name, |settings| {
        settings.set_pnl_global_barriers([SpotFundsPnlBoundsBarrier {
            currency: usd.clone(),
            lower_bound: Some(new_lower),
            upper_bound: None,
            mode: openpit::pretrade::RuleMode::Reject,
        }])
    })?;
assert_eq!(retune.account_blocks.len(), 1);
assert_eq!(retune.account_blocks[0].account_id, retuned_account);

// A force-set beyond the current barrier also returns its recorded block.
let forced = engine
    .configure()
    .set_spot_funds_account_pnl(
        name,
        forced_account,
        openpit::PnlState::Value(outside),
    )?;
assert_eq!(forced.account_blocks.len(), 1);
```

</details>

### Unrealized and Total PnL Bounds

No binding's builder takes the four additional axes, and the
`pnl_bounds_kill_switch` preset does not configure them; Rust can also call the
`set_pnl_axis_*` setters on `SpotFundsSettings` before `SpotFundsPolicy::new`.
On a running engine, retune each axis through the configurator - see
[Dynamic Policy Reconfiguration - Spot Funds: Unrealized and Total PnL Bounds](Dynamic-Policy-Reconfiguration#spot-funds-unrealized-and-total-pnl-bounds).
The axes:

<!-- markdownlint-disable MD013 MD060 -->
| Axis | What it measures, in account currency |
|------|--------------------------------------|
| `AccountUnrealized` | Sum of unrealized PnL over the account's positions. |
| `AccountTotal` | Realized account PnL plus account unrealized PnL. |
| `PositionUnrealized` | Unrealized PnL of each position, compared separately with the same position bounds. |
| `PositionTotal` | Each position's own realized plus unrealized PnL, compared separately with the same position bounds. |
<!-- markdownlint-enable MD013 MD060 -->

Unrealized PnL is what a full close of the owned quantity (`available + held`)
at the current price would add to realized PnL, computed by the same realized
contribution calculation. Balances without an average entry price
are not positions unless their position PnL is halted or they
[lost their average](#cash-and-fee-movements). A position that lost its average
halts these axes with `MissingCostBasis`, or with a higher-priority reason,
until an average is supplied or the position closes; setting its PnL to a number
is not enough. An account-currency balance without an average is cash: it has
zero unrealized PnL even when its position PnL is halted. A flat position has
zero unrealized PnL; a halted realized operand still halts its total. `AccountTotal`
reads an unset account PnL ledger as zero realized PnL, the same implicit zero
the realized barriers use.

The unrealized PnL of a short includes its
[held proceeds](#held-short-sale-proceeds): their amount at the current rate
minus their cost. An unknown cost halts these axes with `MissingCostBasis`, a
missing quote with `MissingFx`. A short in the account currency without an
average is counted for this part when it holds proceeds in another currency.

Each axis has independent global, account-group, and account tiers for every
rule mode, with the
[realized cascade and currency rules](#configuring-barriers). The account tier
wins, including when its currency mismatches a known account currency and
therefore blocks. Group, then global barriers are used only when their currency
matches; without a known account currency, the first in-scope barrier applies.
Bounds are inclusive and never FX-converted. Every position is compared with
the same effective position barrier; there is no per-asset barrier on these
axes.

Valuation needs the account currency and the position's average entry price.
For a non-flat position it uses a mark for asset/account-currency, trying the
direct quote before its inverse, with account -> group -> default resolution.
An asset already in account currency prices at one without a quote, and its
missing average entry price reads as one. Accounting accepts expired quotes; it
does not use bid/ask pricing or order slippage. Missing prices produce
`MissingFx`. Halt reasons, from highest to lowest
priority, are `ArithmeticOverflow`, `MissingAccountCurrency`, `MissingFx`,
`MissingCostBasis`, and `MissingInitialPnl` (which totals can inherit from a
realized operand). Sums propagate the highest-priority halt instead of a
partial value.

The realized bounds are checked first, then `AccountUnrealized`, `AccountTotal`,
`PositionUnrealized`, and `PositionTotal`; the first block wins. With an
effective barrier, a breach, halted value, or account-tier currency mismatch
produces `PnlKillSwitchTriggered` in every funds limit mode. A numeric breach of
a review barrier yields a pre-trade review mark without an account block;
post-trade, retunes, and force-sets do not block for that breach. Numeric
breaches of `Reject` barriers block; halts and account-tier currency mismatches
reject and block in any rule mode. Breach details name
the axis, value, configured bounds and currency; halt details name the axis and
halt reason. Position details also name the asset. An account without effective
axis barriers reads no holdings or market data for these checks.

Check points are pre-trade, dry run, a fill carrying a trade or non-zero fee
when the report has produced no block of its own, an account-PnL force-set, and
a retune that changes an axis's effective barrier. Dry run reports blocks or
review marks without changing state. Holdings adjustments, market-data
publication, and account-currency setters do not check axes.

Moving an account into or out of a group re-evaluates only the realized bounds.
An axis breach exposed by the move leaves the account unblocked, and an
is-blocked query returns false if no other block exists. The next order is
rejected and latches the block for a `Reject` barrier; a review barrier instead
produces a review mark without blocking.

In every mode, rollback of a rejected account-PnL force-set invalidates blocks
carrying that assertion's provenance and re-checks the restored realized PnL
against its current barrier. It does not re-check the additional axes against
the restored state; the next order catches a breach and latches the block for
a `Reject` barrier, or produces a review mark for a review barrier.
Only under `FullSync` can another observer see the unchecked restored state.

In every mode, a fill writes position and account state in several steps.
Only under `FullSync` can an axis evaluation on another thread read an
intermediate state and record a false `PnlKillSwitchTriggered` block on any
axis. That block stays until an admin unblock. `AccountSync` serializes one
account's events and has no such window.

Unrealized and total values are neither stored nor published. Event outcomes
are unchanged, and no binding exposes a value read yet. Rust, C and Go expose
the axis settings; Python, JavaScript and C++ do not expose them yet.

Retune through these calls:

- **Rust**: `settings.set_pnl_axis_global_barriers`,
  `settings.set_pnl_axis_account_group_barriers`, and
  `settings.set_pnl_axis_account_barriers` inside
  `engine.configure().spot_funds(name, |settings| ...)`.
- **C**: `openpit_engine_configure_spot_funds_pnl_bounds_axis`.
- **Go**: `engine.Configure().SpotFundsPnlBoundsAxis(...)`.

Each setter or binding retune selects an axis, with the same tier PATCH
semantics as the [realized retune](#runtime-reconfiguration): omitted tiers stay
unchanged, engaged tiers replace the whole tier, and engaged empty values clear
it. Only changed effective barriers are evaluated, with the same candidate scope
and per-account outcomes for blocks newly recorded by the call. Other axes and
realized bounds stay unchanged; clearing a barrier never releases an existing
block and can expose a fallback that is checked immediately.

The examples below use an account that bought one AAPL at 100 USD. The mark
falls to 90; arming a global `AccountUnrealized` lower bound of -5 USD returns
one outcome naming that account and carrying its block. The engine, purchase,
account currency and market-data service are already set up.

<details><summary>Go</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_wiki_test.go -->
```go
mark, _ := param.NewPriceFromString("90")
if err := marketData.Push(
    aaplID,
    marketdata.NewQuote().WithMark(mark),
    0,
); err != nil {
    panic(err)
}
lower, _ := param.NewPnlFromString("-5")
barrier := policies.SpotFundsPnlBoundsBarrier{
    Mode:       reject.RuleModeReject,
    Currency:   usd,
    LowerBound: optional.Some(lower),
}
retune, err := engine.Configure().SpotFundsPnlBoundsAxis(
    policies.SpotFundsPolicyName,
    policies.SpotFundsPnlBoundsAxisAccountUnrealized,
    []policies.SpotFundsPnlBoundsBarrier{barrier}, nil, nil,
)
if err != nil {
    panic(err)
}
if len(retune.AccountBlocks) != 1 {
    panic("expected one unrealized PnL block")
}
outcome := retune.AccountBlocks[0]
if outcome.AccountID != account ||
    outcome.Block.Code != reject.CodePnlKillSwitchTriggered {
    panic("expected the account's PnL kill-switch block")
}
if outcome.Block.Reason != "pnl kill switch triggered" {
    panic("expected a PnL breach, not a calculation halt")
}
```

</details>

<details><summary>Rust</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_wiki.rs -->
```rust
use openpit::param::{Pnl, Price};
use openpit::pretrade::policies::{
    SpotFundsConfigError, SpotFundsPnlBoundsAxis, SpotFundsPnlBoundsBarrier, SpotFundsPolicy,
};
use openpit::pretrade::RejectCode;
use openpit::{FullSync, Quote};

let name = SpotFundsPolicy::<FullSync, FullSync>::NAME;
market_data.push(
    aapl_id,
    Quote::new().with_mark(Price::from_str("90")?),
    std::time::Duration::ZERO,
)?;
let lower = Pnl::from_str("-5")?;
let retune = engine
    .configure()
    .spot_funds::<SpotFundsConfigError>(name, |settings| {
        settings.set_pnl_axis_global_barriers(
            SpotFundsPnlBoundsAxis::AccountUnrealized,
            [SpotFundsPnlBoundsBarrier {
                currency: usd.clone(),
                lower_bound: Some(lower),
                upper_bound: None,
                mode: openpit::pretrade::RuleMode::Reject,
            }],
        )
    })?;
assert_eq!(retune.account_blocks.len(), 1);
let outcome = &retune.account_blocks[0];
assert_eq!(outcome.account_id, account);
assert_eq!(outcome.block.code, RejectCode::PnlKillSwitchTriggered);
assert_eq!(outcome.block.reason, "pnl kill switch triggered");
```

</details>

### When It Blocks the Account

A barrier resolves through the account -> group -> global cascade, as
[Configuring Barriers](#configuring-barriers) describes. With a known effective
currency, an account-specific mismatch blocks the account, while group/global
mismatches are skipped. Without one, the first in-scope barrier resolves. When a
realized PnL barrier resolves, pre-trade checks reject an account whose PnL is
already `Halted` in any mode, or numerically outside effective `Reject`-mode
bounds. A review barrier's numeric breach produces a review mark without a
block. Post-trade also checks the resulting account-PnL state after applying a
contribution. It applies
the report and publishes its outcomes before checking the resulting numeric or
halted account state and, for a numeric breach of a `Reject` barrier or a halt
under any barrier mode, blocking the whole account across every asset and
instrument. Later pre-trade requests are rejected by that latched engine block,
exactly as described in
[Account Blocking by Engine](Policies#account-blocking-by-engine):

<!-- markdownlint-disable MD013 MD060 -->
| Trigger | Behavior |
|---------|----------|
| An account-specific barrier carries a currency different from the account's effective currency, in any rule mode. | Block the account with `PnlKillSwitchTriggered` on the first policy check or barrier retune; do not fall through to group or global bounds. |
| Numeric account PnL is below the lower bound or above the upper bound of a `Reject` barrier after a post-trade contribution. | Publish the outcome, then block the account with `PnlKillSwitchTriggered`; the engine block rejects subsequent pre-trade requests. |
| A runtime realized-barrier update selects an account from the changed tiers, changes its effective barrier, and finds its current state - including implicit zero for an unset ledger - outside new `Reject`-mode bounds or `Halted` under any mode. | Record and return `PnlKillSwitchTriggered` in the same configurator call; accounts not yet visible to the policy are checked on their next policy access. |
| An administrative account-PnL force-set writes a value outside effective `Reject`-mode bounds. | Apply the correction, return and latch `PnlKillSwitchTriggered` before the call returns. |
| A numeric value breaches an effective review-mode barrier on any PnL axis. | Pre-trade produces a `PnlKillSwitchTriggered` review mark with the barrier's mode, without blocking. Post-trade, retunes, account-PnL adjustments and force-sets, and group membership changes (realized bounds only) record no block for that breach. Dry run reports the mark without changing state; drop copy reports no marks. |
| Account PnL is `Halted`, including `MissingFx`, while an effective account-PnL barrier of any rule mode resolves. | Reject directly on pre-trade with `PnlKillSwitchTriggered`; on post-trade, apply the report and publish any outcomes it produces before blocking with the same code. Without an effective realized barrier, retain and publish the halt without rejecting or blocking through realized bounds; an effective `AccountTotal` barrier still blocks on it at its check points. |
| An unrealized or total axis breaches an effective `Reject` barrier, or halts under an effective barrier of any mode, at pre-trade, dry run, a qualifying fill, or account-PnL force-set. | Return `PnlKillSwitchTriggered` and latch the account block, except in dry run, which only reports it. See [Unrealized and Total PnL Bounds](#unrealized-and-total-pnl-bounds) for the check points and order. |
| An axis-barrier retune changes an effective barrier and finds a `Reject`-mode breach, or a halt or account-tier currency mismatch in any mode. | Record and return the newly inserted account block in the same call. |
<!-- markdownlint-enable MD013 MD060 -->

With no effective realized barrier, numeric updates and newly halted account-PnL
states are stored and published without rejecting or blocking through realized
bounds. That includes an account with no account-specific realized barrier whose
effective currency matches no group or global fallback: it is tracked, never
gated by realized bounds. An effective `AccountTotal` barrier still blocks on
halted total PnL in any mode, or out-of-bounds total PnL in `Reject` mode, at its
check points. An unchanged halt remains stored but is not emitted again.
Position PnL halts never participate in the
realized-bound decision; the additional axes can block on position halts.
Always consume account-adjustment and account-PnL outcomes even when the same
result contains an account block.

## Two Ways to Watch PnL

OpenPit ships two PnL kill switches. They look alike but sit at different trust
boundaries; choose by who computes realized PnL.

<!-- markdownlint-disable MD013 MD060 -->
| | Spot Funds PnL kill switch | [PnlBoundsKillSwitchPolicy](Policies#pnlboundskillswitchpolicy) |
|---|---|---|
| Part of | `SpotFundsPolicy` (shares the funds ledger) | Standalone policy |
| Realized PnL source | Engine-computed from reconciled fills | Externally supplied on the report |
| Barrier axes | Account realized; optionally account unrealized, account total, position unrealized, position total | Settlement asset |
| Barrier scopes | Global, account group, account | Broker (per settlement asset), account+asset |
| Barrier currency | Mandatory; an account-specific mismatch blocks, group/global mismatches are skipped, and without an effective currency the first in-scope barrier resolves | The settlement asset is the axis itself, not a filter on it |
| Fee | Structured `{amount, currency}`, debited from the fee asset and netted into PnL via FX | Scalar on the report, added to the accumulated total |
| FX | Position and account contributions convert independently into account currency; only an account-PnL halt drives the realized bounds, while additional axes can halt on valuation or their realized operands | Not involved |
<!-- markdownlint-enable MD013 MD060 -->

Reach for the Spot Funds kill switch when the engine already reconciles your
fills and you want realized PnL derived from the same source of truth as your
funds. Reach for `PnlBoundsKillSwitchPolicy` when an upstream system is the
authority on realized PnL and hands you a single settlement-asset figure to
watch.

## Rejects

Scope tells you where the code lands, not only what it names. An `order`-scoped
reject refuses one pre-trade request and changes nothing. An `account`-scoped one
raised while reconciling an execution report arrives as an account block rather
than a reject, because the venue's report is already fact: the policy applies
what it can, publishes the outcomes, and blocks the account.

<!-- markdownlint-disable MD013 MD060 -->
| Code | Scope | When |
|------|-------|------|
| `InsufficientFunds` | `order` | The reservation exceeds spendable funds for the asset. A reject under [Enforce](#funds-limit-mode); a pre-trade review mark under ReviewWithHold or ReviewWithoutHold. TrackOnly never emits it. |
| `PositionLimitExceeded` | `order` | The order's worst-case projected position in an asset, on the side the order moves toward, goes beyond its configured [position limit](#position-limit). A review-mode limit's breach uses this code on the pre-trade review mark. The account is not blocked. |
| `UnsupportedOrderType` | `order` | Market order received while in limit-only mode. |
| `MarkPriceUnavailable` | `order` | An order - buy or sell - carries no price and no usable market-data price resolves for it: the instrument is not registered, no quote is available, the quote is stale, or the field the pricing source requires (`mark`, or `ask` / `bid` under `BookTop`) is absent from the quote. |
| `OrderValueCalculationFailed` | `order` | The order value could not be produced: the slippage and pricing cascade failed to derive an effective price, the notional or derived quantity overflowed for the price and trade amount, or an ordinary Buy or Sell [volume order](#order-sizing) carried an explicit zero price. Drop copy is the sole zero-price exception and records zero-sized legs instead of rejecting. |
| `MissingRequiredField` | `order`, `account` | `order`: a required order field - instrument, account ID, side, trade amount, or price - is absent, or a [drop-copy](#funds-limit-mode) order carries no price of its own. `account`: the account-adjustment balance asset is absent, or an execution report (fill or cancel) is missing a required field or the [pre-trade lock](Pre-Trade-Lock) price needed to reconcile its settlement legs. The lock price applies to both buys and sells. |
| `InvalidFieldFormat` | `account` | Any account-adjustment field other than the balance asset could not be read as the type the policy requires. |
| `AccountAdjustmentBoundsExceeded` | `account` | An account adjustment would move `balance`, `held`, or `incoming` outside the bounds carried by the same request. |
| `ArithmeticOverflow` | `order`, `account` | Decimal arithmetic left the representable range or could not be computed exactly. `order`: while holding or projecting a reservation leg, or when a [position-limit](#position-limit) projection cannot be computed exactly. `account`: while applying an account adjustment, reconciling an execution report, or rolling a reservation back. No funds limit mode suppresses it. |
| `PnlKillSwitchTriggered` | `account` | A realized, unrealized, or total PnL account-tier barrier has a currency different from the account's effective currency (reason `pnl barrier currency mismatch`), or an effective barrier resolves and its [PnL](#self-computed-pnl-kill-switch) is outside a configured bound or halted. A review-mode barrier's numeric breach uses this code on the pre-trade review mark without blocking. Axis details identify the measure and, for position axes, the asset. |
| `Other` | `account` | The pre-trade lock carries more than one price for the policy group - two `SpotFundsPolicy` instances share a policy group ID. |
<!-- markdownlint-enable MD013 MD060 -->

## Examples

A minimal, copy-paste-friendly integration of this policy in [Go](https://github.com/openpitkit/pit/tree/main/examples/go/spot_funds)
and [Python](https://github.com/openpitkit/pit/tree/main/examples/python/spot_funds)
covers the limit-only form end to end. For table-driven scenario testing, the
`spot_table` tool is available in [Go](https://github.com/openpitkit/pit/tree/main/examples/go/spot_table)
and [Python](https://github.com/openpitkit/pit/tree/main/examples/python/spot_table),
with bundled [scenario tables](https://github.com/openpitkit/pit/tree/main/examples/tables/spot).

## Related Pages

- [Pre-Trade Lock](Pre-Trade-Lock) - persist and replay the lock price that
  reconciles every fill and cancel; required reading for restart recovery.
- [Account Adjustments](Account-Adjustments) - how to seed and adjust balances.
- [Balance Reconciliation](Balance-Reconciliation) - keep your own books in step
  with engine outcomes.
- [Market Data Pricing](Market-Data-Pricing) - feed live quotes for market-order
  pricing.
- [Dynamic Policy Reconfiguration](Dynamic-Policy-Reconfiguration) - retune
  barriers and position limits, and force-set accumulated PnL at runtime.
- [Account Blocking](Account-Blocking) - lift a latched kill-switch block.
- [Policies](Policies) - the full built-in policy catalog, including the
  standalone [PnlBoundsKillSwitchPolicy](Policies#pnlboundskillswitchpolicy).
