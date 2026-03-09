# Архитектура

Эта страница описывает текущую публичную архитектуру Pit в том виде, как она
реализована в Rust-крейте `openpit` и окружающем workspace.

## Цели проектирования

- **Встраиваемость**: без сетевого hop, без отдельного сервиса и без
  обязательного рантайма.
- **Детерминизм**: один и тот же ввод и одно и то же состояние политик дают
  один и тот же результат.
- **Безопасное поведение по умолчанию**: резервации автоматически откатываются,
  если вызывающий код уничтожает их без явной финализации.
- **Финансовая точность**: доменные значения используют точную десятичную
  арифметику вместо binary floating-point.

## Структура workspace

```text
pit (workspace)
├── crates/openpit   — публичный Rust SDK
└── crates/pit-ffi   — внутренний, непубликуемый C ABI bridge
```

Сегодня именно `openpit` является реальной публичной SDK-поверхностью.
`pit-ffi` существует для bridge-задач, но пока не является завершённым
кросс-языковым продуктовым интерфейсом.

## Публичные пространства имён в `openpit`

- `openpit::param`: доменные типы значений, такие как `Price`, `Pnl`,
  `Asset` и `Quantity`
- `openpit::core`: базовые торговые сущности, такие как `Order` и
  `Instrument`
- `openpit::pretrade`: policy traits, rejects, requests, reservations, reports
  и namespace встроенных политик
- корень крейта: реэкспорт `Engine`, `EngineBuilder`, `EngineBuildError`,
  `Order` и `Instrument`

## Существенная структура модулей

Публичный API намеренно небольшой, но крейт разбит на явные модули, чтобы
зоны ответственности оставались прозрачными.

```text
openpit
├── core/
│   ├── engine.rs            — Engine, EngineBuilder, внутреннее состояние
│   ├── instrument.rs        — Instrument
│   └── order.rs             — Order
├── param/
│   ├── mod.rs               — общая модель ошибок и округления
│   ├── asset.rs             — Asset
│   ├── cash_flow.rs         — CashFlow
│   ├── fee.rs               — Fee
│   ├── pnl.rs               — Pnl
│   ├── position_size.rs     — PositionSize
│   ├── price.rs             — Price
│   ├── quantity.rs          — Quantity
│   ├── side.rs              — Side
│   └── volume.rs            — Volume
└── pretrade/
    ├── context.rs           — read-only context основной стадии
    ├── policies/
    │   ├── order_size_limit.rs  — OrderSizeLimitPolicy
    │   ├── order_validation.rs  — OrderValidationPolicy
    │   ├── pnl_killswitch.rs    — PnlKillSwitchPolicy
    │   └── rate_limit.rs        — RateLimitPolicy
    ├── mutations.rs         — Mutation, Mutations, RiskMutation
    ├── policy.rs            — CheckPreTradeStartPolicy, Policy
    ├── reject.rs            — Reject, RejectScope, RejectCode
    ├── report.rs            — ExecutionReport, PostTradeResult
    ├── request.rs           — Request
    ├── reservation.rs       — Reservation
    ├── handles.rs           — внутренние capability handles
    └── start_pre_trade_time.rs — внутренний wrapper источника времени
```

## Движок

`Engine` — координатор pre-trade пайплайна. Он владеет:

- упорядоченным списком стартовых политик;
- упорядоченным списком политик основной стадии;
- внутренним состоянием, которое политики могут читать или косвенно менять.

Имена политик должны быть уникальны сразу на обеих стадиях.
`EngineBuilder::build()` возвращает `EngineBuildError::DuplicatePolicyName`,
если одно и то же имя встречается более одного раза.

`Engine` создаётся через `Engine::builder()` / `EngineBuilder::new()`.
`EngineBuilder` также реализует `Default`, поэтому доступен
`EngineBuilder::default()`. Builder может собрать пустой движок без политик.

Движок **не потокобезопасен**. Если платформа разделяет его между потоками,
она должна обеспечить синхронизацию вне SDK.

Внутреннее состояние движка живёт за `Rc<RefCell<EngineInner>>`. Отложенные
handle-объекты `Request` и `Reservation` держат только capability-объекты, а
те уже возвращаются к движку через `Weak<RefCell<EngineInner>>`. Это сохраняет
capability isolation: по request или reservation нельзя восстановить публичный
API движка.

**Контракт времени жизни**: `Engine` должен жить дольше всех `Request` и
`Reservation`, полученных из него. Если движок уничтожен, пока request или
reservation ещё существует, вызов execute или финализации вернёт ошибку.
Уничтожение `Reservation` после смерти движка — тихий no-op, потому что
rollback в мёртвый движок бессмыслен.

## Двухстадийный пайплайн

Pit разделяет быстрые admission-фильтры и более тяжёлые проверки, которые
могут резервировать состояние.

```text
Order
  │
  ▼
start_pre_trade()        ← стартовые политики
  │
  ├─ Reject              ← первый отказ останавливает стадию
  │
  ▼
Request                  ← отложенный capability object
  │
  ▼
Request::execute()       ← политики основной стадии
  │
  ├─ Vec<Reject>         ← все отказы собраны,
  │                        мутации откатаны
  ▼
Reservation              ← зарезервированное состояние ждёт финализации
  │
  ├─ commit()            ← сохранить резервацию
  └─ rollback()          ← откатить резервацию
```

Это разделение важно операционно:

- стартовые политики подходят для контролей, которые должны видеть каждый
  запрос и не требуют отката;
- политики основной стадии подходят для проверок, которые могут резервировать
  buying power, notional или другое внутреннее состояние и должны быть
  обратимыми.

## Система мутаций

Политики основной стадии не пишут в состояние движка напрямую. Вместо этого
они регистрируют пары `Mutation`:

- commit-мутацию, применяемую при `commit()` резервации;
- rollback-мутацию, применяемую при откате или при отказе стадии.

Rollback-мутации применяются в обратном порядке. Это не даёт одной отказавшей
политике оставить после себя частично подтверждённое состояние.

Текущие варианты `RiskMutation`:

- `ReserveNotional { asset, amount }`: меняет зарезервированный `notional`
  по расчётному активу
- `SetKillSwitch { id, enabled }`: переключает именованный kill-switch flag

Набор мутаций намеренно закрытый. Расширяемость происходит на уровне policy
слоя, а сам движок остаётся владельцем реальной машины состояний.

Текущие мутации — это set-based действия, а не произвольный delta-язык.
`SetKillSwitch` пишет явное булево состояние, а `ReserveNotional` записывает
размер резервации, выбранный workflow движка.

## Текущие границы

Pit намеренно узок по scope.

- Это pre-trade движок, а не OMS или EMS.
- Он не владеет персистентностью и внешними источниками данных.
- Он не моделирует рыночную связность с конкретными площадками.
- Сейчас он поставляет небольшой набор встроенных стартовых политик, а более
  глубокие проверки, такие как margin или concentration checks, оставляет
  custom-политикам или будущим релизам.

## Связанные страницы

- [Начало работы](ru-Getting-Started) — первая сборка движка
- [Пайплайн pre-trade](ru-Pre-trade-Pipeline) — жизненный цикл и контракт
  вызывающей стороны
- [Политики](ru-Policies) — поведение слоя политик
- [Доменные типы](ru-Domain-Types) — типизированные финансовые значения
