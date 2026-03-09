# Политики

Эта страница объясняет, чем отличаются стадии policy-слоя в Pit, что делают
встроенные политики сегодня и где встраивается custom policy logic.

## Как выбрать стадию

В Pit есть два policy trait'а с разной операционной семантикой.

### CheckPreTradeStartPolicy

Выполняется внутри `start_pre_trade()`. Используйте его для быстрых контролей,
которые должны видеть каждый запрос и не нуждаются в поддержке rollback.

- исполнение останавливается на первом отказе;
- изменения состояния никогда не откатываются;
- политика всё равно может получать post-trade feedback через
  `apply_execution_report()`.

Типовые применения:

- kill switch;
- rate limiting;
- stateless fat-finger filters.

### Policy

Выполняется внутри `Request::execute()`. Используйте его для более глубоких
проверок, которые могут резервировать или менять состояние движка.

- все зарегистрированные политики выполняются даже после ранних отказов;
- мутации собираются как пары commit/rollback;
- движок применяет или откатывает эти мутации атомарно по завершении стадии.

Типовые применения:

- резервирование buying power;
- проверки позиции или concentration;
- margin-подобные контроли.

## Текущие встроенные политики

Текущий SDK поставляет встроенные стартовые политики. Встроенных политик
основной стадии пока нет.

Это осознанный scope choice, а не архитектурное ограничение: Pit уже
поддерживает custom main-stage policies для платформ, которым сегодня нужны
более stateful-контроли.

### OrderValidationPolicy

`openpit::pretrade::policies::OrderValidationPolicy`

Реализует `CheckPreTradeStartPolicy`.

#### Назначение OrderValidation

Выполняет лёгкие структурные проверки входящей заявки.

Текущий набор правил намеренно минимален:

- количество должно быть ненулевым;
- нулевая цена разрешена;
- отрицательная цена разрешена.

#### Конфигурация OrderValidation

```rust
use openpit::pretrade::policies::OrderValidationPolicy;

let policy = OrderValidationPolicy::new();
```

#### Отказы OrderValidation

- Нулевое количество:
  Scope: `Order`
  Code: `InvalidFieldValue`
  Reason: `order quantity must be non-zero`
  Пример details: `requested quantity 0 is not allowed`

### PnlKillSwitchPolicy

`openpit::pretrade::policies::PnlKillSwitchPolicy`

Реализует `CheckPreTradeStartPolicy`.

#### Назначение PnlKillSwitch

Останавливает дальнейшую торговлю, когда накопленный реализованный убыток по
расчётному активу достигает или пересекает настроенный барьер.

#### Операционное поведение PnlKillSwitch

- барьеры отслеживаются по расчётному активу;
- реализованный P&L накапливается по расчётному активу;
- после срабатывания kill switch остаётся активным до явного вызова
  `reset_pnl()`;
- барьер должен быть положительным значением, представляющим максимально
  допустимый убыток; конструктор валидирует, что барьер больше нуля;
- актив без настроенного барьера отклоняется немедленно.

#### Почему PnlKillSwitch важен

Для алгоритмического desk такой контроль нужен не для того, чтобы отклонить
один плохой ордер. Он нужен, чтобы сигнализировать: счёт вошёл в состояние, в
котором автоматическую торговлю нужно остановить, пока host-workflow не
примет дальнейшее решение.

#### Конфигурация PnlKillSwitch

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

#### Отказы PnlKillSwitch

- Нет барьера для расчётного актива:
  Scope: `Order`
  Code: `RiskConfigurationMissing`
  Reason: `pnl barrier missing`
  Пример details: `settlement asset USD has no configured loss barrier`
- Kill switch уже сработал:
  Scope: `Account`
  Code: `PnlKillSwitchTriggered`
  Reason: `pnl kill switch triggered`
  Пример details:
  `realized pnl -120, max allowed loss: 100, settlement asset USD`

### RateLimitPolicy

`openpit::pretrade::policies::RateLimitPolicy`

Реализует `CheckPreTradeStartPolicy`.

#### Назначение RateLimit

Ограничивает число попыток `start_pre_trade()` в скользящем временном окне.

#### Операционное поведение RateLimit

- окно скользящее, а не привязано к календарным интервалам;
- каждая попытка запроса учитывается, включая отклонённые;
- счётчик никогда не откатывается;
- просроченные временные метки удаляются при каждом новом запросе.

#### Почему RateLimit важен

На практике rate limit относится не столько к market microstructure, сколько к
сдерживанию программных отказов: runaway-loop, дублирующих отправок, сломанных
retry и неожиданного fan-out стратегии.

#### Конфигурация RateLimit

```rust
use std::time::Duration;
use openpit::pretrade::policies::RateLimitPolicy;

let policy = RateLimitPolicy::new(100, Duration::from_secs(1));
```

#### Отказы RateLimit

- Окно заполнено:
  Scope: `Order`
  Code: `RateLimitExceeded`
  Reason: `rate limit exceeded`
  Пример details: `submitted 3 orders in 1s window, max allowed: 2`

### OrderSizeLimitPolicy

`openpit::pretrade::policies::OrderSizeLimitPolicy`

Реализует `CheckPreTradeStartPolicy`.

#### Назначение OrderSizeLimit

Отклоняет ордера, которые слишком велики для заданного расчётного актива.

Политика проверяет два измерения независимо:

- `Quantity`: количество единиц базового актива;
- `Volume`: денежный notional ордера.

#### Операционное поведение OrderSizeLimit

- лимиты настраиваются по расчётному активу;
- актив без настроенного лимита отклоняется немедленно;
- переполнение `notional` трактуется как нарушение лимита по `notional`;
- если нарушены и количество, и `notional`, политика возвращает один отказ с
  общим reason и обоими фактами в `details`.

#### Конфигурация OrderSizeLimit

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

#### Отказы OrderSizeLimit

- Нет лимита для расчётного актива:
  Scope: `Order`
  Code: `RiskConfigurationMissing`
  Reason: `order size limit missing`
  Пример details: `settlement asset USD has no configured limit`
- Превышено количество:
  Scope: `Order`
  Code: `OrderQtyExceedsLimit`
  Reason: `order quantity exceeded`
  Пример details: `requested 11, max allowed: 10`
- Превышен `notional`:
  Scope: `Order`
  Code: `OrderNotionalExceedsLimit`
  Reason: `order notional exceeded`
  Пример details: `requested 1010, max allowed: 1000`
- Превышены оба лимита:
  Scope: `Order`
  Code: `OrderExceedsLimit`
  Reason: `order size exceeded`
  Пример details:
  requested quantity 11, max allowed: 10;
  requested notional 1100, max allowed: 1000

## Реализация собственной политики

### Пример стартовой политики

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

### Пример политики основной стадии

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

Имена политик должны быть уникальны в пределах одного экземпляра движка.
Для статического сравнения используйте константу `TYPE::NAME`, а runtime-метод
`name()` держите синхронным с этой константой.

## Python API для custom policy

Python bindings отдают ту же двухстадийную модель для пользовательских
стратегий:

- `openpit.pretrade.CheckPreTradeStartPolicy`
- `openpit.pretrade.Policy`

Вспомогательные типы:

- `openpit.pretrade.PolicyContext`
- `openpit.pretrade.PolicyDecision`
- `openpit.pretrade.PolicyReject`
- `openpit.pretrade.Mutation`
- `openpit.pretrade.RiskMutation`

Пример стратегии для основной стадии:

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

Ошибки Python callback (исключение внутри policy, неверная структура возврата,
неверные поля) считаются runtime failure и пробрасываются исключением.
Обычные бизнес-отказы policy возвращаются как `StartPreTradeResult` и
`ExecuteResult`, а не как исключения.

## Связанные страницы

- [Архитектура](ru-Architecture) — границы движка и модель мутаций
- [Пайплайн pre-trade](ru-Pre-trade-Pipeline) — место политик в жизненном
  цикле ордера
