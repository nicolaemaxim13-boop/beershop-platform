# Бот для Polymarket «Bitcoin Up or Down — 5 хвилин»

Кожні 5 хвилин на Polymarket відкривається ринок: чи буде ціна BTC в кінці вікна
**вища або рівна** (Up) чи **нижча** (Down) за ціну на початку вікна.
Бот знаходить поточний ринок (`btc-updown-5m-<unix час початку>`), рахує
ймовірність Up/Down і купує сторону, яка на біржі коштує дешевше, ніж «справедливо».

## Стратегія

```
P(Up) = Φ( ln(BTC_зараз / BTC_відкриття) / (σ_за_секунду · √секунд_до_кінця) )
```

* σ — волатильність з останніх 60 хвилинних свічок (× `VOL_MULTIPLIER` для запасу).
* Вхід лише в останні `ENTRY_MAX_SEC`…`ENTRY_MIN_SEC` секунд вікна.
* Купуємо, якщо `P − ціна − комісія ≥ MIN_EDGE`.
* Ордер — лімітний FOK по best ask: або виконується повністю по цій ціні, або ніяк.
* Ризик: фіксована ставка `STAKE_USD`, не більше `MAX_TRADES_PER_WINDOW` угод за вікно,
  денний стоп `DAILY_LOSS_LIMIT_USD`, аварійна зупинка — створіть файл `STOP`.

## Запуск

```bash
cd beershop-platform
python -m venv .venv && source .venv/bin/activate
pip install -r polymarket_btc_bot/requirements.txt
cp polymarket_btc_bot/.env.example .env      # відредагуйте
python -m polymarket_btc_bot.bot             # LOG_LEVEL=DEBUG — бачити кожен тік
```

Усі угоди й результати пишуться в `trades.csv`.

## Реальна торгівля

1. Спершу **хоча б кілька днів у `DRY_RUN=true`** — подивіться PnL у `trades.csv`.
2. Поповніть акаунт Polymarket USDC (Polygon).
3. У `.env`: `DRY_RUN=false`, `POLY_PRIVATE_KEY`, `POLY_FUNDER` (адреса вашого
   Polymarket-гаманця), `POLY_SIGNATURE_TYPE` (1 — вхід через email, 2 — Metamask, 0 — EOA).
4. Виграшні позиції після розрахунку ринку треба забрати (redeem) на polymarket.com.

## Важливо

* **Це не гарантія прибутку.** На 5-хв ринках торгують швидкі боти; переваги може не бути,
  а комісії taker її з'їдають. Ставте лише те, що готові втратити.
* Polymarket розраховує ринок за **Chainlink BTC/USD**, а бот бачить Binance (запасний — Coinbase).
  Різниця в кілька доларів біля ціни відкриття може перевернути результат, тому
  паперовий PnL — це оцінка.
* Перевірте актуальні комісії для крипто-ринків Polymarket і встановіть `TAKER_FEE_RATE`.
* Polymarket недоступний у деяких країнах (зокрема США) — дотримуйтесь правил своєї юрисдикції.
* Binance API заблокований у деяких регіонах — тоді бот автоматично бере ціну з Coinbase.

## Тести

```bash
python -m pytest polymarket_btc_bot/tests -q
```
