# GoldBot — бот і платформа для XAUUSD / XAGUSD на Bybit TradFi

Модуль живе окремо від BeerShop (`goldbot/`) і не залежить від його коду.

```
goldbot/
  indicators.py    EMA, RSI, ATR, Donchian (чистий Python)
  strategies.py    trend_pullback (тренд EMA + відкат RSI), breakout (пробій каналу Donchian)
  risk.py          розмір позиції від % ризику, ліміт плеча, денний стоп, торгові години, фільтр спреду
  backtest.py      бектест на тих самих стратегіях і ризик-правилах, що й живий бот
  engine.py        живий цикл: нова закрита свічка → сигнал → перевірки ризику → ордер з SL/TP
  brokers/
    mt5.py         Bybit TradFi через MetaTrader 5 (CFD золото/срібло)
    bybit_v5.py    Bybit V5 REST (перпетуали, category=linear) + публічні котирування
    paper.py       паперова торгівля (синтетичні або реальні котирування Bybit)
  storage.py       SQLite-журнал: події, ордери, equity, налаштування
  api.py           FastAPI: керування ботом, налаштування, бектест, графіки
  web/index.html   веб-панель (українською, працює на телефоні)
```

## Швидкий старт (паперова торгівля, без ризику)

```bash
pip install -r goldbot/requirements.txt
GOLDBOT_API_TOKEN=demo python -m goldbot serve --port 8800
# відкрийте http://127.0.0.1:8800, введіть токен "demo", натисніть «Старт»
```

Реальні котирування в паперовому режимі: `GOLDBOT_PAPER_FEED=bybit` і `GOLDBOT_SYMBOL_MAP=XAUUSD=XAUUSDT,XAGUSD=XAGUSDT`
(перевірте точні символи у списку інструментів Bybit).

## Бектест

```bash
python -m goldbot backtest --symbol XAUUSD --strategy trend_pullback          # синтетичні дані
python -m goldbot backtest --csv xauusd_m15.csv --strategy breakout --risk 0.5 # історія з MT5 (Експорт барів)
python -m goldbot backtest --params '{"ema_fast": 34, "rr": 2.5}' --trades
```

Модель виконання: сигнал на закритті свічки, вхід за ціною відкриття наступної ± половина спреду;
якщо в межах однієї свічки зачеплено і SL, і TP — вважається, що спрацював SL. Синтетичні дані призначені
тільки для перевірки роботи коду; рішення про стратегію приймайте на реальній історії.

## Підключення до Bybit TradFi

Bybit TradFi (золото, срібло, FX, індекси) працює на **MetaTrader 5**. Офіційний пакет `MetaTrader5`
керує запущеним терміналом, тому цей режим працює на **Windows** (або VPS з Windows):

1. Встановіть MT5 з розділу Bybit TradFi, увійдіть у TradFi-рахунок (спершу — демо).
2. У Market Watch знайдіть точні назви символів (у Bybit вони можуть мати суфікс: `XAUUSD+`, `XAUUSD.s` …).
3. `pip install MetaTrader5`, заповніть `.env`:
   ```
   GOLDBOT_BROKER=mt5
   GOLDBOT_SYMBOL_MAP=XAUUSD=XAUUSD+,XAGUSD=XAGUSD+
   MT5_LOGIN=...  MT5_PASSWORD=...  MT5_SERVER=...   # сервер показано в MT5 / кабінеті Bybit
   GOLDBOT_LIVE_CONFIRM=yes
   GOLDBOT_API_TOKEN=<довгий випадковий рядок>
   ```
4. `python -m goldbot serve`. Специфікація контракту (розмір лота, крок, мін. обсяг) береться з терміналу.

Бот бачить і закриває **тільки свої** позиції (за `MT5_MAGIC`); ручні угоди не чіпає.

### Варіант: перпетуали Bybit V5

Якщо торгуєте золото/срібло як безстрокові контракти Bybit (а не CFD у MT5): `GOLDBOT_BROKER=bybit`,
`BYBIT_API_KEY/SECRET`, `BYBIT_ENV=testnet|demo|mainnet`, символи в `GOLDBOT_SYMBOL_MAP`. Для деяких TradFi-продуктів
Bybit вимагає попередньо прийняти угоду в інтерфейсі — без цього API поверне помилку, яку видно в журналі панелі.
API-ключ створюйте **без права виведення коштів** і з прив'язкою до IP.

## Захист

- Живий брокер не запуститься без `GOLDBOT_LIVE_CONFIRM=yes` та `GOLDBOT_API_TOKEN`.
- Ризик на угоду (типово 0,5 %), ліміт плеча, макс. кількість позицій, денний ліміт збитку (зупиняє нові входи до кінця доби UTC).
- Без входів у вихідні та поза торговими годинами (типово 01–20 UTC — оминає щоденну паузу металів), фільтр широкого спреду.
- Кожна угода має стоп-лос на боці брокера, тож позиція захищена навіть якщо бот вимкнеться.
- Кнопка «Закрити все» зупиняє бота і закриває всі його позиції.
- Не виставляйте панель в інтернет без HTTPS/reverse-proxy; токен передається в заголовку `X-Goldbot-Token`.

> Торгівля CFD та деривативами з плечем може призвести до втрати всього депозиту. Почніть з паперового режиму та демо-рахунку;
> результати бектесту не гарантують прибутку.

## API

| Метод | Шлях | Опис |
|---|---|---|
| GET | `/api/status` | стан, equity, позиції, конфіг |
| POST | `/api/bot/start` · `/stop` · `/flatten` · `/step` | керування |
| GET/PUT | `/api/config` | інструменти, стратегія, параметри, ризик |
| GET | `/api/strategies` | стратегії з типовими параметрами |
| GET | `/api/candles/{symbol}` | свічки й котирування |
| GET | `/api/events` · `/api/orders` · `/api/equity` | журнали |
| POST | `/api/backtest` | бектест (синтетика або історія брокера) |

## Тести

```bash
pytest -q goldbot/tests
```
