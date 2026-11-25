<!-- markdownlint-disable MD010 MD033 -->
# Market Data

The market-data service is a shared, in-memory quote cache. Quote producers push
the latest snapshot for each instrument; policies pull the current snapshot when
they need a price. It is the data source the [spot funds](Spot-Funds) policy uses
to price market orders, and it can be passed to any policy that needs live
quotes.

Producers publish snapshots. Readers pull them on demand. The service runs
no background threads and sends no notifications. A read may call the
[account group resolver](#resolving-the-account-group).

Within one engine call, each service keeps the first lookup for each
instrument, account and resolution, including unavailable and expired results.
A fill and its fee share the same FX quote. Execute starts a fresh cache after
pre-trade start. Reads outside engine calls observe current storage.

Policy callbacks use the context's snapshotted operation account and group
instead of resolving them again through public registries.

This page covers registration, synchronization, quote buckets, and the read/write
API. Two related topics live on their own pages:

- [Market Data TTL](Market-Data-TTL) - quote freshness and the eight-tier TTL
  cascade.
- [Market Data Pricing](Market-Data-Pricing) - how the spot funds policy prices
  market orders from the cache.

For the full threading model see [Threading Contract](Threading-Contract).

## Registering Instruments

Every instrument gets a stable identifier the first time it is registered. All
subsequent reads and writes use that identifier, which is cheaper than resolving
the instrument by name on every quote. Registration is one-time; a second attempt
to register the same instrument fails.

## Synchronization

The market-data builder comes from the engine builder via the `market data` builder
method, so its synchronization mode is derived from the engine's - there is no
silent default:

- A **no-sync** engine yields a no-sync, single-threaded service whose internal
  locks are a genuine no-op (free). Push and read it from the same thread the
  engine runs on. Call `full sync` on the market-data builder to upgrade it to
  a fully-synchronized service when a background producer must publish quotes
  concurrently with the engine.
- A **full-sync** or **account-sync** engine yields a fully-synchronized service
  (real locks); it cannot be downgraded.

Across every SDK the engine-builder path is the standard way to obtain a service;
prefer it in all normal code. Where an SDK also exposes a lower-level constructor
for the service, treat it as an advanced escape hatch rather than the default.

## Quote Buckets

Quotes are stored per instrument in three conceptual buckets:

- **Per-account bucket** - a quote targeted at one specific account via [`push for`](#targeted-fan-out-push-for).
- **Per-group bucket** - a quote targeted at an entire [account group](Account-Groups)
  via `push for`.
- **Default bucket** - the "everyone-else" quote written by the plain `push`
  call; internally it is the bucket of the reserved `default account group`
  (id `0`).

A `push for` call targets any combination of individual accounts and groups in
one shot, all sharing the same source age. Passing the `default account group`
in the group list targets the default bucket directly.

## Pushing and Reading Quotes

A `quote` carries an optional `mark`, `bid`, and `ask`. Every publication
replaces the target snapshot in full: a field left unset does not exist in the
new snapshot, and never retains its old value.

Every `push` and `push for` also receives the quote's **source age**: the time
elapsed between the source observing the price and this call. The publisher is
responsible for computing it and for combining partial observations before it
publishes one complete snapshot. The cache measures freshness from the original
observation, not from publication. A producer that observed a quote 20 ms ago
publishes it with a 20 ms source age; under a 50 ms effective TTL, it has about
30 ms of freshness left when it arrives. A negative age is clamped to zero; a
non-finite JavaScript age raises `RangeError`. The bindings take the age as Go
`time.Duration`, Python `datetime.timedelta`, JavaScript `sourceAgeMs`, C++
`std::chrono::nanoseconds`, Rust `std::time::Duration`, or C seconds plus
nanoseconds.

A zero source age explicitly means the quote was observed at the moment of
publication.

A read supplies the **reading account**, an **`account info`** object (which
provides the account group), and a **resolution mode** that
controls which buckets are consulted, in order:

<!-- markdownlint-disable MD013 MD060 -->
| Mode | Buckets consulted |
|------|-------------------|
| `account only` | Per-account only |
| `account then group` | Per-account, then the account's group |
| `account then group then default` | Per-account, then group, then default |
<!-- markdownlint-enable MD013 MD060 -->

`account then group then default` is the widest mode and is what the
[spot funds](Spot-Funds) policy uses internally.

Use `get optional` when absence is normal and `get` when you want to
distinguish an unknown instrument from a quote that exists but is unusable
(the latter raises an error on an expired quote that carries the stale value).

<details>
<summary>Go</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_market_data_test.go -->
```go
// noGroupInfo is a minimal AccountInfo whose reading account has no group.
type noGroupInfo struct{}

func (noGroupInfo) AccountGroup() optional.Option[param.AccountGroupID] {
    return optional.None[param.AccountGroupID]()
}
```

Define the type above at package scope. Run the following code inside a
function.

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_market_data_test.go -->
```go
service, err := openpit.NewEngineBuilder().
    FullSync().
    MarketData(marketdata.InfiniteTTL()).
    Build()
if err != nil {
    panic(err)
}
defer service.Close()

aapl, _ := param.NewAsset("AAPL")
usd, _ := param.NewAsset("USD")
instrument := param.NewInstrument(aapl, usd)

aaplID, err := service.Register(instrument)
if err != nil {
    panic(err)
}

// Publish a full snapshot into the default ("everyone-else") bucket.
mark, _ := param.NewPriceFromString("150")
bid, _ := param.NewPriceFromString("149.5")
ask, _ := param.NewPriceFromString("150.5")
// Caller computes feed-observation-to-call age; the SDK cannot know it.
quoteSourceAge := 20 * time.Millisecond
if err := service.Push(
    aaplID,
    marketdata.NewQuote().WithMark(mark).WithBid(bid).WithAsk(ask),
    quoteSourceAge,
); err != nil {
    panic(err)
}

// Read for an account with no group: the lookup falls through to the
// default bucket. Pass any marketdata.AccountInfo; in policy code this is
// usually the pretrade.Context. The test mirror uses a no-group stub.
accountID := param.NewAccountIDFromUint64(1)
result, err := service.GetOptional(
    aaplID,
    accountID,
    noGroupInfo{},
    marketdata.QuoteResolutionAccountThenGroupThenDefault,
)
if err != nil {
    panic(err)
}
quote, ok := result.Get()
if !ok {
    panic("quote must be present")
}
gotMark, _ := quote.Mark().Get()
if !gotMark.Equal(mark) {
    panic("unexpected mark")
}
gotBid, _ := quote.Bid().Get()
if !gotBid.Equal(bid) {
    panic("unexpected bid")
}

// Resolve recovers the id from the instrument name.
resolved, ok := service.Resolve(instrument)
if !ok || resolved.String() != aaplID.String() {
    panic("unexpected resolve result")
}
```

</details>

<details>
<summary>Python</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_market_data.py -->
```python
import types
from datetime import timedelta

import openpit
import openpit.marketdata

# no_sync: the engine spawns no OS threads; each call runs on the caller's
# thread. See Threading-Contract for the full model.
service = (
    openpit.Engine.builder()
    .no_sync()
    .market_data(openpit.marketdata.QuoteTtl.infinite())
    .build()
)

aapl = openpit.Instrument("AAPL", "USD")
aapl_id = service.register(aapl)

# Publish a full snapshot into the default ("everyone-else") bucket.
# Caller computes feed-observation-to-call age; the SDK cannot know it.
quote_source_age = timedelta(milliseconds=20)
service.push(
    aapl_id,
    openpit.marketdata.Quote(mark="150", bid="149.5", ask="150.5"),
    quote_source_age,
)

# Read for an account with no group: the lookup falls through to the
# default bucket. account_info exposes .account_group returning
# AccountGroupId | None. In policy code this is usually the pre-trade
# context; here we use a simple stand-in.
account_id = openpit.param.AccountId.from_int(1)
account_info = types.SimpleNamespace(account_group=None)
quote = service.get(
    aapl_id,
    account_id,
    account_info,
    openpit.marketdata.QuoteResolution.ACCOUNT_THEN_GROUP_THEN_DEFAULT,
)
assert quote.mark == openpit.param.Price("150")
assert quote.bid == openpit.param.Price("149.5")

# resolve recovers the id from the instrument name.
assert service.resolve(aapl) == aapl_id
```

</details>

<details>
<summary>JavaScript</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/examples_market_data.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { Quote, QuoteTtl } from "@openpit/engine/marketdata";
import { Instrument, Price } from "@openpit/engine/param";

// The engine spawns no threads; each call runs on the caller's thread.
// See Threading-Contract for the full model.
const service = Engine.builder().marketData(QuoteTtl.infinite()).build();

// register returns an InstrumentId; read its numeric value so the same id
// can be reused across calls (the id reads on every push and get below).
const aaplId = service.register(new Instrument("AAPL", "USD")).value;

// Publish a full snapshot into the default ("everyone-else") bucket.
// Caller computes feed-observation-to-call age; the SDK cannot know it.
const quoteSourceAgeMs = 20;
service.push(
  aaplId,
  new Quote({ mark: "150", bid: "149.5", ask: "150.5" }),
  quoteSourceAgeMs,
);

// Read for an account with no group: the lookup falls through to the
// default bucket. accountInfo is any object exposing an `accountGroup`
// getter; in policy code this is usually the pre-trade context. Here we use
// a plain stand-in. The resolution accepts a wire string.
const accountId = 1;
const accountInfo = { accountGroup: null };
const quote = service.get(
  aaplId,
  accountId,
  accountInfo,
  "ACCOUNT_THEN_GROUP_THEN_DEFAULT",
);
if (quote === undefined) {
  throw new Error("quote must be present");
}
if (!quote.mark!.equals(Price.fromString("150"))) {
  throw new Error("unexpected mark");
}
if (!quote.bid!.equals(Price.fromString("149.5"))) {
  throw new Error("unexpected bid");
}

// resolve recovers the id from the instrument name.
if (service.resolve(new Instrument("AAPL", "USD"))!.value !== aaplId) {
  throw new Error("unexpected resolve result");
}
```

</details>

<details>
<summary>C++</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/market_data_test.cpp -->
```cpp
#include <openpit/openpit.hpp>

#include <cassert>
#include <chrono>
#include <optional>
#include <stdexcept>

namespace md = openpit::marketdata;
using openpit::param::AccountGroupId;
using openpit::param::AccountId;
using openpit::param::Price;

// A reading account that belongs to no group: resolution falls through to the
// default bucket. Service::Get accepts any object exposing
// `std::optional<AccountGroupId> AccountGroup() const`; in policy code this is
// usually the pre-trade context. Here we use a no-group stub.
struct NoGroupInfo {
  [[nodiscard]] std::optional<AccountGroupId> AccountGroup() const {
    return std::nullopt;
  }
};

// The engine builder fixes the sync mode; the market-data service derives it
// via the engine-builder path. A no-sync engine yields a no-sync,
// single-threaded service whose locks are a free no-op.
md::Service service =
    md::Builder::FromEngineSyncPolicy(md::QuoteTtl::Infinite(),
                                      openpit::SyncPolicy::None)
        .Build();

const openpit::model::Instrument aapl(::openpit::param::Asset("AAPL"),
                                      ::openpit::param::Asset("USD"));
const md::RegisterResult registration = service.Register(aapl);
assert(registration.status == md::RegisterStatus::Ok);
assert(registration.instrumentId.has_value());
const md::InstrumentId aaplId = registration.instrumentId.value();

// Publish a full snapshot into the default ("everyone-else") bucket.
const Price mark = Price::FromString("150");
const Price bid = Price::FromString("149.5");
const Price ask = Price::FromString("150.5");
// Caller computes feed-observation-to-call age; the SDK cannot know it.
const std::chrono::milliseconds quoteSourceAge(20);
if (service.Push(aaplId, md::Quote().WithMark(mark).WithBid(bid).WithAsk(ask),
                 quoteSourceAge) != md::RegisterStatus::Ok) {
  throw std::runtime_error("quote publication failed");
}

// Read for an account with no group: the lookup falls through to the default
// bucket. Pass any AccountInfo; in policy code this is usually the pre-trade
// context. Here we use a no-group stub.
const AccountId accountId = AccountId::FromUint64(1);
const std::optional<md::Quote> quote =
    service.Find(aaplId, accountId, NoGroupInfo{},
                 md::QuoteResolution::AccountThenGroupThenDefault);
assert(quote.has_value());
assert(quote->Mark() == mark && quote->Bid() == bid);

// Resolve recovers the id from the instrument name.
assert(service.Resolve(aapl) == aaplId);
```

</details>

<details>
<summary>Rust</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_market_data.rs -->
```rust
use std::time::Duration;

use openpit::param::{AccountId, AccountGroupId, Asset, Price};
use openpit::{Engine, Instrument, Quote, QuoteResolution, QuoteTtl};

let service = Engine::builder::<(), (), ()>().no_sync().market_data(QuoteTtl::Infinite).build();

let aapl = Instrument::new(Asset::new("AAPL")?, Asset::new("USD")?);
let aapl_id = service.register(aapl.clone())?;

// Publish a full snapshot into the default ("everyone-else") bucket.
// Caller computes feed-observation-to-call age; the SDK cannot know it.
let quote_source_age = Duration::from_millis(20);
service.push(
    aapl_id,
    Quote::new()
        .with_mark(Price::from_str("150")?)
        .with_bid(Price::from_str("149.5")?)
        .with_ask(Price::from_str("150.5")?),
    quote_source_age,
)?;

// Read for an account with no group: the lookup falls through to the
// default bucket.
let account = AccountId::from_u64(1);
let quote = service
    .get(
        aapl_id,
        account,
        &None::<AccountGroupId>,
        QuoteResolution::AccountThenGroupThenDefault,
    )
    .expect("quote must be present");
assert_eq!(quote.mark, Some(Price::from_str("150")?));
assert_eq!(quote.bid, Some(Price::from_str("149.5")?));

// resolve recovers the id from the instrument name.
assert_eq!(service.resolve(&aapl), Some(aapl_id));
```

</details>

### Resolving the Account Group

A group can be needed to select the quote or to determine its TTL.
Even an account-only read that finds an account quote needs the group when
the instrument has no TTL for that account.

In C, C++, Go, Python and JavaScript, an engine call resolves the supplied
group once before each lookup, even on a cache hit or an account-only read.
Outside an engine call the resolver runs only when the lookup needs it.
Do not re-enter the service through any handle from the resolver. Standalone
reads in Rust, C, C++, Go and Python can hold service read locks during the
callback. Re-entry can deadlock or violate exclusive access.

The resolver can give three answers.

- **a group** - the group bucket (and the group TTL tier) is consulted;
- **no group** - skip the group tier. The default quote is eligible only
  when the selected resolution allows it;
- **could not be determined** - the accessor failed.

A failed resolver stops the read before it can use or populate the shared
quote cache. Another policy reading the same key in the same engine call
can still resolve its group. A successful lookup remains shared for that call.

- C returns `AccountGroupResolutionFailed` and leaves the output untouched.
- Go's `Service.Get` and `Service.GetOptional` return an error matching
  `ErrAccountGroupResolution`. The `*AccountGroupResolutionError` carries
  the panic value or wraps `param.ErrUninitializedAccountGroupID`. The Go
  handle holds a read lock during the callback. Do not call back into the
  service or close it from `AccountGroup`.
- Python propagates `account_group` exceptions from both `get` and `get_optional`.
- JavaScript propagates getter exceptions. An absent `accountGroup`,
  `undefined` or `null` means no group. Any other value must be an
  `AccountGroupId` or the read throws `TypeError`.
- C++ rethrows an `AccountGroup()` exception from `Service::Get` or
  `Service::Find` with its original type once the native frame has unwound.
- Rust's `AccountInfo::group` returns `Option<AccountGroupId>`. Resolve
  fallible inputs with `get_with_group_resolver`. Its outer result reports
  resolver errors and its inner result reports the quote lookup.

## Targeted Fan-Out: `push for`

`push for` fans a single complete quote out to a list of accounts and a list of
groups in one call. All targets share the same source age. Passing the `default
account group` in the group list writes the default bucket. Calling `push for`
with both lists empty is a caller error (`no target`).

<details>
<summary>Go</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_market_data_test.go -->
```go
groupID, _ := param.NewAccountGroupIDFromUint32(7)

// Fan out to two accounts and one group simultaneously.
if err := service.PushFor(
    aaplID,
    marketdata.NewQuote().WithMark(mark),
    0,
    []param.AccountID{
        param.NewAccountIDFromUint64(10),
        param.NewAccountIDFromUint64(11),
    },
    []param.AccountGroupID{groupID},
); err != nil {
    panic(err)
}

// Read back for account 10 under AccountOnly - hits the per-account bucket.
result, err := service.GetOptional(
    aaplID,
    param.NewAccountIDFromUint64(10),
    noGroupInfo{},
    marketdata.QuoteResolutionAccountOnly,
)
if err != nil {
    panic(err)
}
quote, ok := result.Get()
if !ok {
    panic("quote must be present for account 10")
}
gotMark, _ := quote.Mark().Get()
if !gotMark.Equal(mark) {
    panic("unexpected mark for account 10")
}
```

</details>

<details>
<summary>Python</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_market_data.py -->
```python
group_id = openpit.param.AccountGroupId.from_int(7)

# Fan out to two accounts and one group simultaneously.
service.push_for(
    aapl_id,
    openpit.marketdata.Quote(mark="150"),
    timedelta(),
    [
        openpit.param.AccountId.from_int(10),
        openpit.param.AccountId.from_int(11),
    ],
    [group_id],
)

# Read back for account 10 under AccountOnly - hits the per-account bucket.
account_info = types.SimpleNamespace(account_group=None)
quote = service.get(
    aapl_id,
    openpit.param.AccountId.from_int(10),
    account_info,
    openpit.marketdata.QuoteResolution.ACCOUNT_ONLY,
)
assert quote.mark == openpit.param.Price("150")
```

</details>

<details>
<summary>JavaScript</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/examples_market_data.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { Quote, QuoteTtl } from "@openpit/engine/marketdata";
import { Instrument, Price } from "@openpit/engine/param";

const service = Engine.builder().marketData(QuoteTtl.infinite()).build();
const aaplId = service.register(new Instrument("AAPL", "USD")).value;

const groupId = 7;

// Fan out to two accounts and one group simultaneously.
service.pushFor(aaplId, new Quote({ mark: "150" }), 0, [10, 11], [groupId]);

// Read back for account 10 under ACCOUNT_ONLY - hits the per-account
// bucket.
const accountInfo = { accountGroup: null };
const quote = service.get(aaplId, 10, accountInfo, "ACCOUNT_ONLY");
if (quote === undefined) {
  throw new Error("quote must be present for account 10");
}
if (!quote.mark!.equals(Price.fromString("150"))) {
  throw new Error("unexpected mark for account 10");
}
```

</details>

<details>
<summary>C++</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/market_data_test.cpp -->
```cpp
#include <openpit/openpit.hpp>

#include <cassert>
#include <chrono>
#include <optional>
#include <stdexcept>

namespace md = openpit::marketdata;
using openpit::param::AccountGroupId;
using openpit::param::AccountId;
using openpit::param::Price;

md::Service service =
    md::Builder::FromEngineSyncPolicy(md::QuoteTtl::Infinite(),
                                      openpit::SyncPolicy::None)
        .Build();
const md::RegisterResult registration =
    service.Register(openpit::model::Instrument(
        ::openpit::param::Asset("AAPL"), ::openpit::param::Asset("USD")));
assert(registration.status == md::RegisterStatus::Ok);
assert(registration.instrumentId.has_value());
const md::InstrumentId aaplId = registration.instrumentId.value();

const Price mark = Price::FromString("150");
const AccountGroupId groupId = AccountGroupId::FromUint32(7);

struct NoGroupInfo {
  [[nodiscard]] std::optional<AccountGroupId> AccountGroup() const {
    return std::nullopt;
  }
};

// Fan out to two accounts and one group simultaneously.
if (service.PushFor(aaplId, md::Quote().WithMark(mark),
                    std::chrono::nanoseconds::zero(),
                    {AccountId::FromUint64(10), AccountId::FromUint64(11)},
                    {groupId}) != md::RegisterStatus::Ok) {
  throw std::runtime_error("quote publication failed");
}

// Read back for account 10 under AccountOnly - hits the per-account bucket.
const std::optional<md::Quote> quote =
    service.Find(aaplId, AccountId::FromUint64(10), NoGroupInfo{},
                 md::QuoteResolution::AccountOnly);
assert(quote.has_value() && quote->Mark() == mark);
```

</details>

<details>
<summary>Rust</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_market_data.rs -->
```rust
use std::time::Duration;

use openpit::param::{AccountGroupId, AccountId, Asset, Price};
use openpit::{Engine, Instrument, Quote, QuoteResolution, QuoteTtl};

let service = Engine::builder::<(), (), ()>().no_sync().market_data(QuoteTtl::Infinite).build();
let aapl_id = service.register(Instrument::new(Asset::new("AAPL")?, Asset::new("USD")?))?;

let group_id = AccountGroupId::from_u32(7)?;

// Fan out to two accounts and one group simultaneously.
service.push_for(
    aapl_id,
    Quote::new().with_mark(Price::from_str("150")?),
    Duration::ZERO,
    &[AccountId::from_u64(10), AccountId::from_u64(11)],
    &[group_id],
)?;

// Read back for account 10 under AccountOnly - hits the per-account bucket.
let quote = service
    .get(
        aapl_id,
        AccountId::from_u64(10),
        &None::<AccountGroupId>,
        QuoteResolution::AccountOnly,
    )
    .expect("quote must be present");
assert_eq!(quote.mark, Some(Price::from_str("150")?));
```

</details>

## Replace Quote Snapshots

Each publication is a complete observation. A mark-only observation removes the
stored `bid` and `ask`; it does not retain them from an earlier observation. If
a source delivers fields separately, its publisher must combine only the fields
that belong to the same observation and publish one snapshot with that
observation's source age.

<details>
<summary>Go</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_market_data_test.go -->
```go
service, err := openpit.NewEngineBuilder().
    FullSync().
    MarketData(marketdata.InfiniteTTL()).
    Build()
if err != nil {
    panic(err)
}
defer service.Close()

aapl, _ := param.NewAsset("AAPL")
usd, _ := param.NewAsset("USD")
aaplID, err := service.Register(param.NewInstrument(aapl, usd))
if err != nil {
    panic(err)
}

mark, _ := param.NewPriceFromString("100")
bid, _ := param.NewPriceFromString("99")
ask, _ := param.NewPriceFromString("101")
if err := service.Push(
    aaplID,
    marketdata.NewQuote().WithMark(mark).WithBid(bid).WithAsk(ask),
    0,
); err != nil {
    panic(err)
}

// A mark-only observation clears bid and ask.
newMark, _ := param.NewPriceFromString("105")
if err := service.Push(
    aaplID,
    marketdata.NewQuote().WithMark(newMark),
    0,
); err != nil {
    panic(err)
}

accountID := param.NewAccountIDFromUint64(1)
result, err := service.GetOptional(
    aaplID,
    accountID,
    noGroupInfo{},
    marketdata.QuoteResolutionAccountThenGroupThenDefault,
)
if err != nil {
    panic(err)
}
quote, ok := result.Get()
if !ok {
    panic("quote must be present")
}
gotMark, _ := quote.Mark().Get()
if !gotMark.Equal(newMark) {
    panic("unexpected mark after replacement")
}
if quote.Bid().IsSet() {
    panic("bid must be unset after replacement")
}
if quote.Ask().IsSet() {
    panic("ask must be unset after replacement")
}
```

</details>

<details>
<summary>Python</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_market_data.py -->
```python
import types
from datetime import timedelta

import openpit
import openpit.marketdata

service = (
    openpit.Engine.builder()
    .no_sync()
    .market_data(openpit.marketdata.QuoteTtl.infinite())
    .build()
)
aapl_id = service.register(openpit.Instrument("AAPL", "USD"))

service.push(
    aapl_id,
    openpit.marketdata.Quote(mark="100", bid="99", ask="101"),
    timedelta(),
)

# A mark-only observation clears bid and ask.
service.push(aapl_id, openpit.marketdata.Quote(mark="105"), timedelta())

account_id = openpit.param.AccountId.from_int(1)
account_info = types.SimpleNamespace(account_group=None)
quote = service.get(
    aapl_id,
    account_id,
    account_info,
    openpit.marketdata.QuoteResolution.ACCOUNT_THEN_GROUP_THEN_DEFAULT,
)
assert quote.mark == openpit.param.Price("105")
assert quote.bid is None
assert quote.ask is None
```

</details>

<details>
<summary>JavaScript</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/examples_market_data.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { Quote, QuoteTtl } from "@openpit/engine/marketdata";
import { Instrument, Price } from "@openpit/engine/param";

const service = Engine.builder().marketData(QuoteTtl.infinite()).build();
const aaplId = service.register(new Instrument("AAPL", "USD")).value;

service.push(aaplId, new Quote({ mark: "100", bid: "99", ask: "101" }), 0);

// A mark-only observation clears bid and ask.
service.push(aaplId, new Quote({ mark: "105" }), 0);

const accountInfo = { accountGroup: null };
const quote = service.get(
  aaplId,
  1,
  accountInfo,
  "ACCOUNT_THEN_GROUP_THEN_DEFAULT",
)!;
if (!quote.mark!.equals(Price.fromString("105"))) {
  throw new Error("unexpected mark after replacement");
}
if (quote.bid !== undefined) {
  throw new Error("bid must be unset after replacement");
}
if (quote.ask !== undefined) {
  throw new Error("ask must be unset after replacement");
}
```

</details>

<details>
<summary>C++</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/market_data_test.cpp -->
```cpp
#include <openpit/openpit.hpp>

#include <cassert>
#include <chrono>
#include <optional>
#include <stdexcept>

namespace md = openpit::marketdata;
using openpit::param::AccountGroupId;
using openpit::param::AccountId;
using openpit::param::Price;

md::Service service =
    md::Builder::FromEngineSyncPolicy(md::QuoteTtl::Infinite(),
                                      openpit::SyncPolicy::None)
        .Build();
const md::RegisterResult registration =
    service.Register(openpit::model::Instrument(
        ::openpit::param::Asset("AAPL"), ::openpit::param::Asset("USD")));
assert(registration.status == md::RegisterStatus::Ok);
assert(registration.instrumentId.has_value());
const md::InstrumentId aaplId = registration.instrumentId.value();

const Price bid = Price::FromString("99");
const Price ask = Price::FromString("101");
if (service.Push(aaplId,
                 md::Quote()
                     .WithMark(Price::FromString("100"))
                     .WithBid(bid)
                     .WithAsk(ask),
                 std::chrono::nanoseconds::zero()) != md::RegisterStatus::Ok) {
  throw std::runtime_error("quote publication failed");
}

// A mark-only observation clears bid and ask.
const Price newMark = Price::FromString("105");
if (service.Push(aaplId, md::Quote().WithMark(newMark),
                 std::chrono::nanoseconds::zero()) != md::RegisterStatus::Ok) {
  throw std::runtime_error("quote publication failed");
}

struct NoGroupInfo {
  [[nodiscard]] std::optional<AccountGroupId> AccountGroup() const {
    return std::nullopt;
  }
};

const AccountId accountId = AccountId::FromUint64(1);
const std::optional<md::Quote> quote =
    service.Find(aaplId, accountId, NoGroupInfo{},
                 md::QuoteResolution::AccountThenGroupThenDefault);
assert(quote.has_value());
assert(quote->Mark() == newMark);
assert(!quote->Bid().has_value());
assert(!quote->Ask().has_value());
```

</details>

<details>
<summary>Rust</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_market_data.rs -->
```rust
use std::time::Duration;

use openpit::param::{AccountId, AccountGroupId, Asset, Price};
use openpit::{Engine, Instrument, Quote, QuoteResolution, QuoteTtl};

let service = Engine::builder::<(), (), ()>().no_sync().market_data(QuoteTtl::Infinite).build();
let aapl_id = service.register(Instrument::new(Asset::new("AAPL")?, Asset::new("USD")?))?;

service.push(
    aapl_id,
    Quote::new()
        .with_mark(Price::from_str("100")?)
        .with_bid(Price::from_str("99")?)
        .with_ask(Price::from_str("101")?),
    Duration::ZERO,
)?;

// A mark-only observation clears bid and ask.
service.push(
    aapl_id,
    Quote::new().with_mark(Price::from_str("105")?),
    Duration::ZERO,
)?;

let account = AccountId::from_u64(1);
let quote = service
    .get(
        aapl_id,
        account,
        &None::<AccountGroupId>,
        QuoteResolution::AccountThenGroupThenDefault,
    )
    .expect("quote must be present");
assert_eq!(quote.mark, Some(Price::from_str("105")?));
assert_eq!(quote.bid, None);
assert_eq!(quote.ask, None);
```

</details>

## Clearing a Quote

`clear` hides the current quote for an instrument across all three buckets without
unregistering it. A subsequent read reports the quote as absent, just as if it
had never been pushed, while the instrument keeps its identifier. Pushing again
restores visibility. Clearing an unknown instrument is a no-op.

<details>
<summary>Go</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/go/examples_market_data_test.go -->
```go
service, err := openpit.NewEngineBuilder().
    FullSync().
    MarketData(marketdata.InfiniteTTL()).
    Build()
if err != nil {
    panic(err)
}
defer service.Close()

aapl, _ := param.NewAsset("AAPL")
usd, _ := param.NewAsset("USD")
aaplID, err := service.Register(param.NewInstrument(aapl, usd))
if err != nil {
    panic(err)
}

mark, _ := param.NewPriceFromString("200")
if err := service.Push(
    aaplID,
    marketdata.NewQuote().WithMark(mark),
    0,
); err != nil {
    panic(err)
}

// Clear hides the quote but keeps the instrument registered.
service.Clear(aaplID)
accountID := param.NewAccountIDFromUint64(1)
result, err := service.GetOptional(
    aaplID, accountID, noGroupInfo{},
    marketdata.QuoteResolutionAccountThenGroupThenDefault,
)
if err != nil {
    panic(err)
}
if result.IsSet() {
    panic("quote must be absent after clear")
}

// Pushing again restores a quote for the same id.
recovered, _ := param.NewPriceFromString("210")
if err := service.Push(
    aaplID,
    marketdata.NewQuote().WithMark(recovered),
    0,
); err != nil {
    panic(err)
}
result, err = service.GetOptional(
    aaplID, accountID, noGroupInfo{},
    marketdata.QuoteResolutionAccountThenGroupThenDefault,
)
if err != nil {
    panic(err)
}
quote, ok := result.Get()
if !ok {
    panic("quote must be present after recovery push")
}
if got, _ := quote.Mark().Get(); !got.Equal(recovered) {
    panic("unexpected mark after recovery push")
}
```

</details>

<details>
<summary>Python</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/python/tests/integration/test_examples_market_data.py -->
```python
import types
from datetime import timedelta

import openpit
import openpit.marketdata

service = (
    openpit.Engine.builder()
    .no_sync()
    .market_data(openpit.marketdata.QuoteTtl.infinite())
    .build()
)
aapl_id = service.register(openpit.Instrument("AAPL", "USD"))

account_id = openpit.param.AccountId.from_int(1)
account_info = types.SimpleNamespace(account_group=None)

service.push(aapl_id, openpit.marketdata.Quote(mark="200"), timedelta())

# clear hides the quote but keeps the instrument registered.
service.clear(aapl_id)
assert (
    service.get_optional(
        aapl_id,
        account_id,
        account_info,
        openpit.marketdata.QuoteResolution.ACCOUNT_THEN_GROUP_THEN_DEFAULT,
    )
    is None
)

# Pushing again restores a quote for the same id.
service.push(aapl_id, openpit.marketdata.Quote(mark="210"), timedelta())
assert (
    service.get_optional(
        aapl_id,
        account_id,
        account_info,
        openpit.marketdata.QuoteResolution.ACCOUNT_THEN_GROUP_THEN_DEFAULT,
    )
    is not None
)
```

</details>

<details>
<summary>JavaScript</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/js/tests/examples_market_data.test.ts -->
```ts
import { Engine } from "@openpit/engine";
import { Quote, QuoteTtl } from "@openpit/engine/marketdata";
import { Instrument } from "@openpit/engine/param";

const service = Engine.builder().marketData(QuoteTtl.infinite()).build();
const aaplId = service.register(new Instrument("AAPL", "USD")).value;

const accountInfo = { accountGroup: null };
const read = () => service.get(aaplId, 1, accountInfo, "ACCOUNT_THEN_GROUP_THEN_DEFAULT");

service.push(aaplId, new Quote({ mark: "200" }), 0);

// clear hides the quote but keeps the instrument registered.
service.clear(aaplId);
if (read() !== undefined) {
  throw new Error("quote must be absent after clear");
}

// Pushing again restores a quote for the same id.
service.push(aaplId, new Quote({ mark: "210" }), 0);
if (read() === undefined) {
  throw new Error("quote must be present after recovery push");
}
```

</details>

<details>
<summary>C++</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/bindings/cpp/test/wiki/market_data_test.cpp -->
```cpp
#include <openpit/openpit.hpp>

#include <cassert>
#include <chrono>
#include <optional>
#include <stdexcept>

namespace md = openpit::marketdata;
using openpit::param::AccountGroupId;
using openpit::param::AccountId;
using openpit::param::Price;

md::Service service =
    md::Builder::FromEngineSyncPolicy(md::QuoteTtl::Infinite(),
                                      openpit::SyncPolicy::None)
        .Build();
const md::RegisterResult registration =
    service.Register(openpit::model::Instrument(
        ::openpit::param::Asset("AAPL"), ::openpit::param::Asset("USD")));
assert(registration.status == md::RegisterStatus::Ok);
assert(registration.instrumentId.has_value());
const md::InstrumentId aaplId = registration.instrumentId.value();

struct NoGroupInfo {
  [[nodiscard]] std::optional<AccountGroupId> AccountGroup() const {
    return std::nullopt;
  }
};

const AccountId accountId = AccountId::FromUint64(1);
if (service.Push(aaplId, md::Quote().WithMark(Price::FromString("200")),
                 std::chrono::nanoseconds::zero()) != md::RegisterStatus::Ok) {
  throw std::runtime_error("quote publication failed");
}

// Clear hides the quote but keeps the instrument registered.
service.Clear(aaplId);
assert(!service
            .Find(aaplId, accountId, NoGroupInfo{},
                  md::QuoteResolution::AccountThenGroupThenDefault)
            .has_value());

// Pushing again restores a quote for the same id.
if (service.Push(aaplId, md::Quote().WithMark(Price::FromString("210")),
                 std::chrono::nanoseconds::zero()) != md::RegisterStatus::Ok) {
  throw std::runtime_error("quote publication failed");
}
assert(service
           .Find(aaplId, accountId, NoGroupInfo{},
                 md::QuoteResolution::AccountThenGroupThenDefault)
           .has_value());
```

</details>

<details>
<summary>Rust</summary>

<!-- markdownlint-disable-next-line MD013 -->
<!-- Test mirror: https://github.com/openpitkit/pit/blob/main/crates/openpit/tests/examples_market_data.rs -->
```rust
use std::time::Duration;

use openpit::param::{AccountId, AccountGroupId, Asset, Price};
use openpit::{Engine, Instrument, Quote, QuoteResolution, QuoteTtl};

let service = Engine::builder::<(), (), ()>().no_sync().market_data(QuoteTtl::Infinite).build();
let aapl_id = service.register(Instrument::new(Asset::new("AAPL")?, Asset::new("USD")?))?;

let account = AccountId::from_u64(1);
let read = |id| {
    service
        .get(
            id,
            account,
            &None::<AccountGroupId>,
            QuoteResolution::AccountThenGroupThenDefault,
        )
        .ok()
};

service.push(
    aapl_id,
    Quote::new().with_mark(Price::from_str("200")?),
    Duration::ZERO,
)?;
assert!(read(aapl_id).is_some());

// clear hides the quote but keeps the instrument registered.
service.clear(aapl_id);
assert!(read(aapl_id).is_none());

// Pushing again restores a quote for the same id.
service.push(
    aapl_id,
    Quote::new().with_mark(Price::from_str("210")?),
    Duration::ZERO,
)?;
let quote = read(aapl_id).expect("quote must be present");
assert_eq!(quote.mark, Some(Price::from_str("210")?));
```

</details>

## Related Pages

- [Market Data TTL](Market-Data-TTL) - quote freshness and the eight-tier TTL
  cascade.
- [Market Data Pricing](Market-Data-Pricing) - market-order pricing from the
  quote cache.
- [Spot Funds](Spot-Funds) - uses market data to price market orders.
- [Account Groups](Account-Groups) - account group identifiers; membership drives
  `account then group` and `account then group then default` resolution and the
  TTL cascade group tiers.
- [Policies](Policies) - the full built-in policy catalog.
- [Domain Types](Domain-Types) - the `price` and `instrument` value types used
  here.
