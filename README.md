[![Public API Python SDK](banner.png)](https://public.com/api)

![Version](https://img.shields.io/badge/version-0.2.2-brightgreen?style=flat-square)
![Python](https://img.shields.io/badge/python-3.9%2B-blue?style=flat-square)
![License](https://img.shields.io/badge/license-Apache%202.0-green?style=flat-square)

# Public API Python SDK

A Python SDK for interacting with the Public Trading API, providing a simple and intuitive interface for trading operations, market data retrieval, account management, and real-time order and trade updates over a WebSocket.

## Table of Contents

- [Installation](#installation)
- [Quick Start](#quick-start)
- [Async Quick Start](#async-quick-start)
- [API Reference](#api-reference)
  - [Client Configuration](#client-configuration) — API key, token validity, default account
  - [Account Management](#account-management) — accounts, portfolio, history
  - [Market Data](#market-data) — quotes, instruments, historic bars, event-contract bars & discovery
  - [Options Trading](#options-trading) — expirations, chains, greeks
  - [Order Management](#order-management) — preflight, spreads, brackets, placing, tracking & searching orders
  - [Price Subscription](#price-subscription)
  - [Order & Trade Stream (WebSocket)](#order--trade-stream-websocket) — push updates for orders and fills, no polling
- [Async Client](#async-client)
  - [Configuration](#configuration) & [Context Manager](#context-manager)
  - [Market Data](#market-data-1) & [Order Placement and Tracking](#order-placement-and-tracking)
  - [Async Price Subscriptions](#async-price-subscriptions)
  - [Async Order & Trade Stream](#async-order--trade-stream)
  - [Error Handling (Async)](#error-handling-async)
- [Examples](#examples)
- [Error Handling](#error-handling)
- [Important Notes](#important-notes)

## Installation

### From PyPI

```bash
$ pip install publicdotcom-py
```

Requires Python 3.9 or later. The dependencies (`requests`, `httpx`, `pydantic`, `websockets`) are installed for you. From 0.2.0 on, [`websockets`](https://websockets.readthedocs.io/) 15.0 or later is required for the [order & trade stream](#order--trade-stream-websocket).

### Run locally

```bash
$ python3 -m venv .venv
$ source .venv/bin/activate
$ pip install .

$ pip install -e .
$ pip install -e ".[dev]"  # for dev dependencies

$ # run example
$ python examples/example.py
```

### Run tests

```bash
$ pytest
```

### Run examples

Inside of the examples folder are multiple python scripts showcasing specific ways to use the SDK. To run these Python files, first add your `API_SECRET_KEY` and `DEFAULT_ACCOUNT_NUMBER` to the `.env.example` file and change the filename to `.env`.

## Quick Start

```python
from public_api_sdk import PublicApiClient, PublicApiClientConfiguration, ApiKeyAuthConfig

# Initialize the client
client = PublicApiClient(
    ApiKeyAuthConfig(api_secret_key="INSERT_API_SECRET_KEY"),
    config=PublicApiClientConfiguration(
        default_account_number="INSERT_ACCOUNT_NUMBER"
    )
)

# Get accounts
accounts = client.get_accounts()

# Get a quote
from public_api_sdk import OrderInstrument, InstrumentType

quotes = client.get_quotes([
    OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY)
])

# Clean up when done (cancels subscriptions and releases resources)
client.close()
```

## Async Quick Start

The SDK ships an `AsyncPublicApiClient` for use in `async`/`await` code. It uses [`httpx`](https://www.python-httpx.org/) as the HTTP transport, so no background threads are needed.

```python
import asyncio
from public_api_sdk import (
    AsyncPublicApiClient,
    AsyncPublicApiClientConfiguration,
    ApiKeyAuthConfig,
    OrderInstrument,
    InstrumentType,
)

async def main():
    async with AsyncPublicApiClient(
        auth_config=ApiKeyAuthConfig(api_secret_key="INSERT_API_SECRET_KEY"),
        config=AsyncPublicApiClientConfiguration(
            default_account_number="INSERT_ACCOUNT_NUMBER"
        ),
    ) as client:
        accounts = await client.get_accounts()

        quotes = await client.get_quotes([
            OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY)
        ])
        for q in quotes:
            print(f"{q.instrument.symbol}: ${q.last}")

asyncio.run(main())
```

The `async with` block automatically cancels any active price subscriptions, closes any open order & trade streams and closes the HTTP connection when the block exits — no `try/finally` or manual `close()` call required.

## API Reference

### Client Configuration

The `PublicApiClient` is initialized with an API secret key create in your settings page at public.com and optional configuration. The SDK client will handle generation and refresh of access tokens:

```python
from public_api_sdk import PublicApiClient, PublicApiClientConfiguration
from public_api_sdk.auth_config import ApiKeyAuthConfig

config = PublicApiClientConfiguration(
    default_account_number="INSERT_ACCOUNT_NUMBER",  # Optional default account
)

client = PublicApiClient(
        ApiKeyAuthConfig(api_secret_key="INSERT_API_SECRET_KEY"),
        config=config
    )
```

#### Access Token Validity

`ApiKeyAuthConfig` accepts an optional `validity_minutes` argument (default: `15`) that controls how long each minted access token stays valid on the server. Valid range is **5 to 1440 minutes (24 hours)**; values outside this range raise `ValueError`.

```python
# Long-lived session for a batch job — refresh every ~1 hour
client = PublicApiClient(
    ApiKeyAuthConfig(
        api_secret_key="INSERT_API_SECRET_KEY",
        validity_minutes=60,
    ),
    config=config,
)
```

The SDK automatically refreshes the token ahead of its expiry (5 minutes of slack), so you don't need to manage refresh yourself — longer `validity_minutes` just means fewer token-mint round trips.

#### Default Account Number

The `default_account_number` configuration option simplifies API calls by eliminating the need to specify `account_id` in every method call. When set, any method that accepts an optional `account_id` parameter will automatically use the default account number if no account ID is explicitly provided.

```python
# With default_account_number configured
from public_api_sdk import (
    PublicApiClient,
    PublicApiClientConfiguration,
    ApiKeyAuthConfig,
    OrderInstrument,
    InstrumentType,
)

config = PublicApiClientConfiguration(
    default_account_number="INSERT_ACCOUNT_NUMBER"
)

client = PublicApiClient(
        ApiKeyAuthConfig(api_secret_key="INSERT_API_SECRET_KEY"), 
        config=config
    )

instruments = [
    OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
    OrderInstrument(symbol="MSFT", type=InstrumentType.EQUITY)
]

# No need to specify account_id
portfolio = client.get_portfolio()  # Uses default account number
quotes = client.get_quotes(instruments)   # Uses default account number

# You can still override with a specific account
other_portfolio = client.get_portfolio(account_id="DIFFERENT123")  # Uses "DIFFERENT123"
```

```python
# Without default_account_number
config = PublicApiClientConfiguration()

client = PublicApiClient(
        ApiKeyAuthConfig(api_secret_key="INSERT_API_SECRET_KEY"), 
        config=config
    )

# Must specify account_id for each call
portfolio = client.get_portfolio(account_id="INSERT_ACCOUNT_NUMBER")  # Required
quotes = client.get_quotes(instruments, account_id="INSERT_ACCOUNT_NUMBER")  # Required
```

This is particularly useful when working with a single account, as it reduces code repetition and makes the API calls cleaner.

### Account Management

#### Get Accounts

Retrieve all accounts associated with the authenticated user.

```python
accounts_response = client.get_accounts()
for account in accounts_response.accounts:
    print(f"Account ID: {account.account_id}, Type: {account.account_type}")
```

#### Get Portfolio

Get a snapshot of account portfolio including positions, equity, buying power, open orders, and multi-leg option strategies.

```python
portfolio = client.get_portfolio(account_id="YOUR_ACCOUNT_NUMBER")  # account_id optional if default set
print(f"Total equity: {portfolio.equity}")
print(f"Buying power: {portfolio.buying_power}")

# Day-trade buying power equals buying_power when the account is not enabled
# for it; None if the API omits it
print(f"Day-trade buying power: {portfolio.buying_power.day_trade_buying_power}")

# Cash, total account value, and withdrawal availability (all optional/nullable)
print(f"Cash: {portfolio.cash}, total value: {portfolio.total_account_value}")
if portfolio.available_to_withdraw:
    print(f"Available to withdraw: {portfolio.available_to_withdraw.available_to_withdraw}")

# Positions include the strategy IDs they belong to (empty list if not part of any strategy)
for position in portfolio.positions:
    if position.strategy_ids:
        print(f"{position.instrument.symbol} is part of strategies: {position.strategy_ids}")

# Multi-leg option strategies (e.g. spreads). Null if the backend does not support strategies.
if portfolio.strategies:
    for strategy in portfolio.strategies:
        print(f"\n{strategy.display_name} (id={strategy.strategy_id})")
        print(f"  Quantity: {strategy.quantity}, current value: ${strategy.current_value}")
        for leg in strategy.option_legs:
            print(f"  {leg.position_type} {leg.ratio_quantity}x {leg.symbol}")
```

#### Get Account History

Retrieve paginated account history with optional filtering.

```python
from public_api_sdk import HistoryRequest

history = client.get_history(
    HistoryRequest(page_size=10),
    account_id="YOUR_ACCOUNT"
)
```

#### Get Unrealized Tax Lots

Retrieve unrealized tax lots for an account. Requires the `trading.read` scope. Money and quantity fields are exposed as `Decimal`; `date` fields (`as_of`, `open_date`, `expiration_date`) are plain `YYYY-MM-DD` strings.

```python
# Account-wide summary of unrealized lots, grouped by symbol.
summary = client.get_unrealized_tax_lots(account_id="YOUR_ACCOUNT")
print(f"As of {summary.as_of}, total P/L: {summary.total_profit_loss}")
for lot in summary.lots:
    print(f"{lot.symbol}: {lot.quantity} @ unit cost {lot.unit_cost}, gain/loss {lot.gain_loss}")

# Per-symbol detail — every individual lot for the symbol.
# Pass an optional `price` to recompute current value and gain/loss at that price.
detail = client.get_unrealized_tax_lots_for_symbol(
    "AAPL", account_id="YOUR_ACCOUNT", price="160.00"
)
for lot in detail.lots or []:
    print(f"opened {lot.open_date} ({lot.term}): {lot.quantity} shares, gain/loss {lot.gain_loss}")

# CSV export, base64-encoded.
import base64

csv_file = client.get_unrealized_tax_lots_csv(account_id="YOUR_ACCOUNT")
if csv_file.base64_data:
    with open(csv_file.file_name or "tax_lots.csv", "wb") as fh:
        fh.write(base64.b64decode(csv_file.base64_data))
```

### Market Data

#### Get Quotes

Retrieve real-time quotes for multiple instruments. Each `Quote` includes the last/bid/ask, volume, open interest, previous close, a one-day change breakdown, and option-specific details (strike, mid price, and greeks) when the instrument is an option.

```python
from public_api_sdk import OrderInstrument, InstrumentType

quotes = client.get_quotes([
    OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
    OrderInstrument(symbol="GOOGL", type=InstrumentType.EQUITY)
])

for quote in quotes:
    print(f"{quote.instrument.symbol}: ${quote.last} (prev close ${quote.previous_close})")
    if quote.one_day_change:
        print(f"  1d change: ${quote.one_day_change.change} ({quote.one_day_change.percent_change}%)")
```

For option quotes (either via `get_quotes` on an `OPTION` instrument, or the calls/puts inside `get_option_chain`), `quote.option_details` exposes greeks and mid price:

```python
if quote.option_details:
    print(f"Strike: ${quote.option_details.strike_price}, mid: ${quote.option_details.mid_price}")
    if quote.option_details.greeks:
        g = quote.option_details.greeks
        print(f"  Δ={g.delta} Γ={g.gamma} Θ={g.theta} ν={g.vega} IV={g.implied_volatility}")
```

> All fields on `GreekValues` are optional — the API may omit greeks for illiquid or expired contracts. Always guard with `if quote.option_details.greeks:` before reading individual values.

For bond quotes, `quote.bond_details` exposes bond-specific pricing (markup, minimum size, and suggested prices). All of its fields are optional strings:

```python
if quote.bond_details:
    print(f"Ask markup: {quote.bond_details.ask_markup}, min buy: {quote.bond_details.min_buy_amount}")
```

#### Get Instrument Details

Get detailed information about a specific instrument, including trading permissions, short-selling availability, option price increments, and type-specific details (bond or crypto).

```python
from public_api_sdk import (
    BondInstrumentDetails,
    CryptoInstrumentDetails,
    ShortingAvailability,
    InstrumentType,
)

instrument = client.get_instrument(
    symbol="AAPL",
    instrument_type=InstrumentType.EQUITY
)

print(f"Symbol: {instrument.instrument.symbol}")
print(f"Type: {instrument.instrument.type}")
print(f"Exchange: {instrument.exchange_name}")  # e.g. "NASDAQ"; None when not provided
print(f"Trading: {instrument.trading}")
print(f"Fractional Trading: {instrument.fractional_trading}")
print(f"Option Trading: {instrument.option_trading}")
print(f"Option Spread Trading: {instrument.option_spread_trading}")

# Short-selling — only populated for shortable equities
if instrument.shorting_availability:
    print(f"Shorting: {instrument.shorting_availability.value}")
    if instrument.shorting_availability == ShortingAvailability.HARD_TO_BORROW:
        print(f"  HTB rate: {instrument.hard_to_borrow_percentage_rate}%")

# Option price increments — present for optionable equities
if instrument.option_contract_price_increments:
    inc = instrument.option_contract_price_increments
    print(f"Option increments: below $3 = {inc.increment_below_3}, above $3 = {inc.increment_above_3}")

# Type-specific details (polymorphic on payload_type)
details = instrument.instrument_details
if isinstance(details, CryptoInstrumentDetails):
    print(f"Crypto precision: qty={details.crypto_quantity_precision}, price={details.crypto_price_precision}")
    print(f"Tradable in NY: {details.tradable_in_new_york}")
elif isinstance(details, BondInstrumentDetails):
    print(f"Bond outstanding: {details.has_outstanding}")
```

#### Get All Instruments

Retrieve all available trading instruments with optional filtering.

```python
from public_api_sdk import InstrumentsRequest, InstrumentType, TradingPermission

instruments = client.get_all_instruments(
    InstrumentsRequest(
        type_filter=[InstrumentType.EQUITY],
        trading_filter=[TradingPermission.BUY_AND_SELL],
    )
)
```

#### Search Bonds

Filtered, paged search for fixed income instruments from the bonds hub. All
filters are optional — combine them to narrow down results.

```python
from decimal import Decimal

from public_api_sdk import BondSearchRequest, BondType, RatingCategory, SortDirection

page = client.search_bonds(
    BondSearchRequest(
        bond_type=[BondType.TREASURY, BondType.CORPORATE],
        rating_category=RatingCategory.INVESTMENT_GRADE,
        min_current_yield=Decimal("4.0"),
        callable=False,
        page_size=50,
        sort_property="maturityDate",
        sort_direction=SortDirection.ASC,
    )
)

print(f"{page.total_elements} bonds across {page.total_pages} pages")
for bond in page.content:
    print(f"{bond.symbol}: {bond.description_short} — yield {bond.current_yield}")
```

#### Get Bond Details

Retrieve comprehensive details for a single bond — pricing, ratings, coupon
schedule, and maturity information. Requires the `marketdata` scope.

```python
bond = client.get_bond_details(symbol="912810TM0-BOND")

print(f"Issuer: {bond.issuer}")
print(f"Coupon: {bond.coupon} ({bond.coupon_frequency})")
print(f"Maturity: {bond.maturity_date} ({bond.days_until_maturity} days)")
print(f"Current price: {bond.current_price}, yield: {bond.current_yield}")
print(f"Rating: {bond.rating} ({bond.rating_category})")
```

#### Get Historic Bar Data

Fetch OHLCV bar data for any symbol over a standard time period. The response is split into three sessions — `bars.pre_market`, `bars.regular_market`, and `bars.after_market` — each containing a list of `Bar` objects.

```python
from public_api_sdk import BarPeriod

bars = client.get_bars("AAPL", BarPeriod.YEAR)

print(f"Total expected bars: {bars.total_expected_bars}")
for bar in bars.regular_market.bars:
    print(f"  {bar.timestamp}  O={bar.open}  H={bar.high}  L={bar.low}  C={bar.close}  V={bar.volume}")
```

Available periods: `DAY`, `WEEK`, `MONTH`, `QUARTER`, `HALF_YEAR`, `YEAR`, `FIVE_YEARS`, `TEN_YEARS`, `ALL`, `YTD`, `SINCE_PURCHASE`.

##### Aggregation override

Override the bar size by passing an `aggregation`:

```python
from public_api_sdk import BarAggregation, BarPeriod

# Today's intraday bars at 5-minute resolution
bars = client.get_bars("AAPL", BarPeriod.DAY, aggregation=BarAggregation.FIVE_MINUTES)

# Past week at 30-minute resolution
bars = client.get_bars("AAPL", BarPeriod.WEEK, aggregation=BarAggregation.THIRTY_MINUTES)
```

Available aggregations: `ONE_MINUTE`, `FIVE_MINUTES`, `TEN_MINUTES`, `FIFTEEN_MINUTES`, `THIRTY_MINUTES`, `ONE_HOUR`, `ONE_DAY`, `ONE_WEEK`, `ONE_MONTH`, `THREE_MONTHS`, `SIX_MONTHS`, `ONE_YEAR`.

##### Instrument type

`get_bars` defaults to `InstrumentType.EQUITY`. Pass `instrument_type` to request bars for crypto, options, indices, or event contracts:

```python
from public_api_sdk import BarAggregation, BarPeriod, InstrumentType

# Bitcoin year-to-date, hourly bars
bars = client.get_bars(
    "BTC",
    BarPeriod.YTD,
    instrument_type=InstrumentType.CRYPTO,
    aggregation=BarAggregation.ONE_HOUR,
)

# Index bars
bars = client.get_bars("SPX", BarPeriod.YEAR, instrument_type=InstrumentType.INDEX)
```

Supported values: `EQUITY`, `CRYPTO`, `OPTION`, `INDEX`, `EVENTCONTRACT`. Any other `InstrumentType` raises `ValueError`. To chart several contracts of one event together, use [`get_event_contract_bars`](#get-event-contract-bars).

##### Trading session toggle

For DAY equity charts, `trading_session_toggle` controls which sessions are included:

- `TradingSessionToggle.REGULAR_HOURS` — 9:30 AM - 4:00 PM ET only
- `TradingSessionToggle.REGULAR_AND_EXTENDED_HOURS` — 4:00 AM - 8:00 PM ET (server default when omitted)
- `TradingSessionToggle.ALL_SESSIONS` — midnight-to-midnight, adding the overnight ATS sessions

```python
from public_api_sdk import BarPeriod, TradingSessionToggle

bars = client.get_bars(
    "AAPL",
    BarPeriod.DAY,
    trading_session_toggle=TradingSessionToggle.ALL_SESSIONS,
)

# Overnight buckets are only populated with ALL_SESSIONS
if bars.pre_market_overnight:
    print(f"Overnight 00:00-04:00 bars: {len(bars.pre_market_overnight.bars)}")
if bars.post_market_overnight:
    print(f"Overnight 20:00-24:00 bars: {len(bars.post_market_overnight.bars)}")
```

##### Last regular trading session close

`bars.last_regular_trading_session_close` is a `LastSessionClose` model (or `None`) carrying the prior session's close price and change:

```python
last = bars.last_regular_trading_session_close
if last is not None:
    print(f"Prior close: ${last.close} on {last.close_date}  ({last.percent_change}%)")
```

##### IPO date and leading fill

For recently listed assets, pass `ipo_date` (the asset's IPO / first-trade date, `YYYY-MM-DD`). When the asset is younger than the requested period, the server fetches a finer aggregation over the available post-IPO history (so the chart isn't a straight diagonal) and returns `bars.leading_fill` — a `LeadingFill` model (or `None`) describing the flat, non-scrubbable lead-in to draw from the period start to the first real bar:

```python
from public_api_sdk import BarPeriod

bars = client.get_bars(
    "NEWCO",
    BarPeriod.YEAR,
    ipo_date="2026-07-20",  # YYYY-MM-DD
)

fill = bars.leading_fill
if fill is not None:
    # Draw `fill.count` flat grey bars at `fill.value` from
    # fill.start_timestamp (period start) to fill.end_timestamp (first real bar).
    if fill.included_in_total_expected_bars:
        # DAY: `count` is a subset of the fixed-session total_expected_bars —
        # the real bars start at index `count`.
        real_bars_start = fill.count
    else:
        # Non-DAY: additive — prepend `count` grey bars in front of the real
        # series (total slots = fill.count + bars.total_expected_bars).
        total_slots = fill.count + bars.total_expected_bars
```

When `ipo_date` is omitted, behavior is unchanged. A future or unparseable value is ignored server-side. Not applied to the DAY chart, and `leading_fill` is never emitted for the DAY chart or the `ALL` / `SINCE_PURCHASE` periods.

##### Performance since purchase

Use `BarPeriod.SINCE_PURCHASE` with a `purchase_date` to chart performance from a specific entry point:

```python
bars = client.get_bars(
    "AAPL",
    BarPeriod.SINCE_PURCHASE,
    purchase_date="2024-01-02",  # YYYY-MM-DD
)

if bars.total_gain_loss is not None:
    print(f"Gain/loss since purchase: ${bars.total_gain_loss} ({bars.total_gain_loss_percentage}%)")
```

#### Get Event Contract Bars

Fetch chart bars for up to **8** event contracts (prediction-market outcomes) belonging to one event. `event_id` is the `-EVENT` grouping id; `symbols` are its `-EVENTCONTRACT` symbols. `period` is one of `DAY`, `WEEK`, `MONTH`, `ALL`, measured back from now — or from the event's close time once it has stopped trading, so bars never run past the last trade.

```python
from public_api_sdk import EventContractBarPeriod

charts = client.get_event_contract_bars(
    "KALSHI.KXBALANCESHEET-EO26-EVENT",
    EventContractBarPeriod.WEEK,
    [
        "KALSHI.KXBALANCESHEET-EO26-6.6.Y-EVENTCONTRACT",
        "KALSHI.KXBALANCESHEET-EO26-6.6.N-EVENTCONTRACT",
    ],
)
for chart in charts.charts:
    print(f"{chart.symbol}: {chart.current_price} (prev close {chart.previous_close_price})")
    for bar in chart.bars:
        print(f"  {bar.timestamp}  C={bar.close}")
```

- Prices and OHLC values are in **dollars from 0.00 to 1.00** for the side the symbol names — a `.N` symbol carries the NO prices. The price is the implied probability; multiply by 100 for cents / percent.
- Bars start at the first period with a price, so charts in one response can start at different timestamps — **align them by timestamp, not by index**.
- A symbol is omitted from `charts` when it is unknown, has no candles, or has no price in the period. If none of the symbols have data the API returns 404 (`NotFoundError`).
- Passing no symbols, more than 8 symbols, or an empty `event_id` raises `ValueError` before any request is sent.

#### Browse Event Contracts

Discover prediction-market events: list the categories, page through event summaries, then fetch one event's outcomes and YES/NO contracts with current pricing. None of these calls take an account ID.

```python
from collections import defaultdict

from public_api_sdk import (
    EventFrequency,
    EventSortingMode,
    EventSummaryFilters,
    EventSummaryRequest,
)

# 1. Categories (pass a category value to get_event_summary)
for category in client.get_event_categories().categories:
    print(category.category, category.subcategories)

# 2. Event summaries — up to 100 per page, paginated with next_token
request = EventSummaryRequest(
    sorting_mode=EventSortingMode.VOLUME,  # default; also EXPIRATION, RECENTLY_ADDED
    category="Economics",
    display_resolved_events=False,
)
page = client.get_event_summary(request)
for event in page.content:
    print(f"{event.event_symbol}: {event.title} (volume {event.volume})")
while page.next_token:
    request.next_token = page.next_token
    page = client.get_event_summary(request)

# Group recurring events (e.g. 15-minute windows) by series ticker
by_series = defaultdict(list)
for event in page.content:
    # "KALSHI.KXBTC15M-26OCT161345" → "KXBTC15M"
    by_series[event.series].append(event.event_symbol)

# Filter by frequency (event_symbols defaults to [] = every event) ...
page = client.get_event_summary(
    EventSummaryRequest(
        filters=EventSummaryFilters(frequencies=[EventFrequency.FIFTEEN_MINUTES])
    )
)
# ... or by event symbol
page = client.get_event_summary(
    EventSummaryRequest(
        filters=EventSummaryFilters(
            event_symbols=["KALSHI.KXBALANCESHEET-EO26"],
            frequencies=[EventFrequency.ALL],
        )
    )
)

# 3. Event details — outcomes, contracts, timeline, CFTC terms
details = client.get_event_details("KALSHI.KXBALANCESHEET-EO26")
print(f"{details.title} [{details.exchange}] — {details.outcome_count} outcomes")
for outcome in details.outcomes:
    print(f"  {outcome.title}: {outcome.state} / {outcome.trading} (floor strike {outcome.floor_strike})")
    for contract in outcome.contracts:
        print(f"    {contract.predicted_outcome}: bid {contract.bid} ask {contract.ask} p={contract.probability}")
```

- `series` on `EventSummary` and `EventDetails` is the series ticker taken from `event_symbol` (`KALSHI.KXBTC15M-26OCT161345` → `KXBTC15M`). The API does not return it; the SDK derives it, and it is `None` when the symbol is not of the form `EXCHANGE.SERIES-SUFFIX`. It is not included in `model_dump()`.
- Contract prices are in **dollars from 0.00 to 1.00**; `probability` is the YES contract's last price (1 minus it for the NO contract).
- `get_event_details(..., include_all_outcomes=False)` returns only a short list of up to 8 outcomes; `outcome_count` still reports the full number.
- An unknown `event_symbol` returns HTTP 400 with error code `7004` (`ValidationError`, check `error.error_code`). An empty `event_symbol` raises `ValueError` before any request is sent.
- Enum fields in responses (`exchange`, `state`, `settled_outcome`, `trading`, `predicted_outcome`, `frequencies`) fall back to `UNKNOWN` for values this SDK version does not know yet.
- `EventSummary.symbols` lists related instruments (e.g. `BTC-CRYPTO`, `IBIT`) and is often empty; an event's YES/NO contracts come from `get_event_details`.

#### Trade Recurring Markets (15-Minute Windows)

Helpers for recurring markets such as the 15-minute "Up or Down" windows (`KXBTC15M`, `KXETH15M`, `KXEURUSD15M`, ...): find the window trading now, read its YES/NO prices, buy a side, and wait for the result. They are built on the discovery and order endpoints above and have async counterparts on `AsyncPublicApiClient`.

```python
from datetime import timedelta

from public_api_sdk import EventFrequency

# 1. The window trading now (None if the next one is not listed yet) ...
event = client.get_current_event("KXBTC15M", category="Crypto", subcategory="BTC")
# ... or wait until it is listed (polls every 30 s; timeout=None waits forever)
event = client.wait_for_current_event("KXBTC15M", timeout=300)
# Other frequencies: client.get_current_event("KXBTCD", EventFrequency.ONE_HOUR)

# 2. Its single outcome and YES/NO contracts
outcome = client.get_event_details(event.event_symbol).outcome
print(outcome.title)                          # "Target Price: $82,438.08"
print(outcome.close_time, outcome.seconds_left, outcome.is_tradable)
print(outcome.yes.symbol, outcome.yes.bid, outcome.yes.ask)
print(outcome.no.symbol, outcome.no.bid, outcome.no.ask)

# 3. Buy a side with a DAY limit order at its ask (rounded up to a whole cent)
preview = client.preflight_buy_event_contract(outcome.yes, quantity=1)
print(preview.estimated_cost)                 # includes commission and exchange fee
order = client.buy_event_contract(outcome.yes, quantity=1)
order = client.buy_event_contract(outcome.yes, quantity=1, limit_price="0.85")
order.wait_for_fill(timeout=outcome.seconds_left)

# 4. Wait for the result (a 15-minute window settles a few minutes after close)
result = client.wait_for_settlement(event.event_symbol, timeout=900)
print(result.settled_outcome, result.winner.symbol, result.won(outcome.yes))
```

- `get_current_event` returns the open event of the series that closes soonest. It skips windows whose close has passed: the API keeps listing a window as unresolved for a few minutes after it closes. `frequency` defaults to `FIFTEEN_MINUTES`; `category`/`subcategory` only narrow the search. `wait_for_current_event` raises `WaitTimeoutError` when `timeout` passes.
- `EventDetails.outcome` is the only outcome of a single-outcome event, else `None`. On `EventOutcome`: `yes`/`no` are its contracts, `close_time` comes from `timeline`, `seconds_left` is computed on each access (0 after close), and `is_tradable` requires `STATE_OPEN`, `BUY_AND_SELL` and a close time still ahead — `state` alone still says `STATE_OPEN` after close. After settlement, `winner` is the contract that paid out and `won(contract)` says whether a contract (or symbol) did; both are `None` before a YES/NO settlement. None of these are serialized.
- `buy_event_contract` takes a contract from `get_event_details` or a contract symbol (then `limit_price` is required). `limit_price` must be whole cents between 0.01 and 0.99; prices can carry tenths of a cent, so the default ask is rounded *up* to stay at or above it. It returns a `NewOrder` (`AsyncNewOrder` for the async client). Fees are about $0.02 per contract, and the API rejects buys priced too close to $1.00 ("Price is too high for any profit").
- `wait_for_settlement` polls every 20 s and returns the settled `EventOutcome`; pass `outcome_id` for events with several outcomes. It raises `WaitTimeoutError` when `timeout` passes.

### Options Trading

#### Get Option Expirations

Retrieve available option expiration dates for an underlying instrument.

```python
from public_api_sdk import OptionExpirationsRequest, OrderInstrument, InstrumentType

expirations = client.get_option_expirations(
    OptionExpirationsRequest(
        instrument=OrderInstrument(
            symbol="AAPL", 
            type=InstrumentType.EQUITY
        )
    )
)
print(f"Available expirations: {expirations.expirations}")
```

#### Get Option Chain

Retrieve the option chain for a specific expiration date.

```python
from public_api_sdk import OptionChainRequest, OrderInstrument, InstrumentType

option_chain = client.get_option_chain(
    OptionChainRequest(
        instrument=OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
        expiration_date=expirations.expirations[0]
    )
)
```

#### Get Option Greeks

Get Greeks for a single option contract (OSI format). The API may return a symbol without any greeks (e.g. for illiquid contracts), and individual greek fields can be null — always guard before reading them.

```python
greeks = client.get_option_greek(
    osi_symbol="AAPL260116C00270000"
)
if greeks.greeks:
    print(f"Delta: {greeks.greeks.delta}, Gamma: {greeks.greeks.gamma}")
else:
    print("No greeks available for this contract")
```

For multiple option symbols, use `get_option_greeks` (plural):

```python
greeks_response = client.get_option_greeks(
    osi_symbols=["AAPL260116C00270000", "AAPL260116P00270000"]
)
for greek in greeks_response.greeks:
    if greek.greeks:
        print(f"{greek.symbol}: Δ={greek.greeks.delta} Γ={greek.greeks.gamma} IV={greek.greeks.implied_volatility}")
```

#### Get Strategy Quote

Get combined pricing for a multi-leg option strategy, including a signed quote for each leg. The spec's leg model is exposed as `StrategyOrderLeg` (renamed to avoid colliding with the order `OrderLeg`).

```python
from public_api_sdk import (
    OpenCloseIndicator,
    OrderSide,
    StrategyOrderLeg,
    StrategyQuoteRequest,
)

quote = client.get_strategy_quote(
    StrategyQuoteRequest(
        base_symbol="AAPL",
        option_legs=[
            StrategyOrderLeg(
                symbol="AAPL260116C00190000",
                side=OrderSide.BUY,
                open_close_indicator=OpenCloseIndicator.OPEN,
                ratio_quantity=1,
            ),
            StrategyOrderLeg(
                symbol="AAPL260116C00200000",
                side=OrderSide.SELL,
                open_close_indicator=OpenCloseIndicator.OPEN,
                ratio_quantity=1,
            ),
        ],
    ),
    account_id="YOUR_ACCOUNT",
)
print(f"{quote.strategy_name}: price {quote.price}, bid {quote.bid}, ask {quote.ask} ({quote.debit_credit})")
for leg in quote.strategy_legs:
    signed = leg.quote
    if signed:
        print(f"  {leg.side} {leg.ratio_quantity}x {leg.instrument.symbol}: bid {signed.bid} / ask {signed.ask}")
```

### Order Management

#### Market Session Selection

When placing equity orders, you can optionally specify the market session using the `equity_market_session` parameter:

- `EquityMarketSession.CORE` - Trade during regular market hours (9:30 AM - 4:00 PM ET)
- `EquityMarketSession.EXTENDED` - Trade during pre-market (4:00 AM - 9:30 AM ET) and after-hours (4:00 PM - 8:00 PM ET)
- `EquityMarketSession.TWENTY_FOUR_HOURS` - Trade around the clock, including the overnight sessions

```python
from public_api_sdk import EquityMarketSession

# For regular market hours
equity_market_session=EquityMarketSession.CORE

# For extended hours trading
equity_market_session=EquityMarketSession.EXTENDED

# For 24-hour trading
equity_market_session=EquityMarketSession.TWENTY_FOUR_HOURS
```

This parameter is optional and applies to both preflight calculations and order placement for equity instruments.

#### Preflight Calculations

##### Equity Preflight

Calculate estimated costs and impact before placing an equity order.

```python
from public_api_sdk import PreflightRequest, OrderSide, OrderType, TimeInForce, OrderInstrument, InstrumentType
from public_api_sdk import OrderExpirationRequest, EquityMarketSession
from decimal import Decimal

preflight_request = PreflightRequest(
    instrument=OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
    order_side=OrderSide.BUY,
    order_type=OrderType.LIMIT,
    expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
    quantity=10,
    limit_price=Decimal("227.50"),
    equity_market_session=EquityMarketSession.CORE  # Optional: CORE or EXTENDED
)

preflight_response = client.perform_preflight_calculation(preflight_request)
commission = preflight_response.estimated_commission or 0
execution_fee = preflight_response.estimated_execution_fee or 0
print(f"Estimated commission: ${commission:.2f}")
print(f"Estimated execution fee: ${execution_fee:.2f}")
print(f"Order value: ${preflight_response.order_value:.2f}")

# Short-selling diagnostics — populated when the order side is SELL and the
# instrument is a shortable equity.
if preflight_response.short_selling:
    ss = preflight_response.short_selling
    print(f"Shorting: {ss.availability.value}, uptick rule: {ss.uptick_rule.value}")
    if ss.hard_to_borrow_percentage_rate is not None:
        print(f"  HTB rate: {ss.hard_to_borrow_percentage_rate}%")
```

##### Short-Sale Preflight

For quantity-based equity short-sale estimates, use `preflight_short_order()`. The SDK sets the API-required short intent for you: `orderSide=SELL` and `openCloseIndicator=OPEN`. Notional short orders are not supported.

```python
short_preflight = client.preflight_short_order(
    symbol="AAPL",
    quantity=Decimal("10"),
    order_type=OrderType.LIMIT,
    limit_price=Decimal("227.50"),
    equity_market_session=EquityMarketSession.CORE,
)

if short_preflight.short_selling:
    ss = short_preflight.short_selling
    print(f"Shorting: {ss.availability.value}, uptick rule: {ss.uptick_rule.value}")
```

The same helper exists on `AsyncPublicApiClient`; just `await` it.

> Pass `validate_order=False` on the request to run a hypothetical "what-if" calculation that **doesn't** check the order against your current account state (buying power, permissions, etc.). The server defaults to `true`. The same flag is accepted on `PreflightMultiLegRequest`.

```python
hypothetical = client.perform_preflight_calculation(
    PreflightRequest(
        instrument=OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
        order_side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
        quantity=1000,                 # more than account buying power
        limit_price=Decimal("227.50"),
        validate_order=False,          # skip account-state checks
    )
)
```

##### Multi-Leg Preflight

Calculate estimated costs for complex multi-leg option strategies.

```python
from datetime import datetime, timezone
from decimal import Decimal
from public_api_sdk import (
    PreflightMultiLegRequest,
    OrderLegRequest,
    LegInstrument,
    LegInstrumentType,
    OrderSide,
    OrderType,
    OpenCloseIndicator,
    OrderExpirationRequest,
    TimeInForce,
)

preflight_multi = PreflightMultiLegRequest(
    order_type=OrderType.LIMIT,
    expiration=OrderExpirationRequest(
        time_in_force=TimeInForce.GTD,
        expiration_time=datetime(2025, 12, 1, tzinfo=timezone.utc)
    ),
    quantity=1,
    limit_price=Decimal("3.45"),
    legs=[
        OrderLegRequest(
            instrument=LegInstrument(symbol="AAPL251024C00110000", type=LegInstrumentType.OPTION),
            side=OrderSide.SELL,
            open_close_indicator=OpenCloseIndicator.OPEN,
            ratio_quantity=1
        ),
        OrderLegRequest(
            instrument=LegInstrument(symbol="AAPL251024C00120000", type=LegInstrumentType.OPTION),
            side=OrderSide.BUY,
            open_close_indicator=OpenCloseIndicator.OPEN,
            ratio_quantity=1
        )
    ]
)

# Calculate preflight to get strategy details and costs
preflight_result = client.perform_multi_leg_preflight_calculation(preflight_multi)

# Display results
print("\n" + "="*70)
print(f"Strategy: {preflight_result.strategy_name}")
print("="*70)

print(f"\nOrder Details:")
print(f"  Order Type: {preflight_multi.order_type.value}")
print(f"  Quantity: {preflight_multi.quantity}")
print(f"  Limit Price: ${preflight_multi.limit_price}")

print(f"\nLegs:")
for i, leg in enumerate(preflight_multi.legs, 1):
    print(f"  {i}. {leg.side.value} {leg.instrument.symbol}")

cost = float(preflight_result.estimated_cost or 0)
cost_label = "Debit (Cost)" if cost > 0 else "Credit"
print(f"\nCost Analysis:")
print(f"  {cost_label}: ${abs(cost):.2f}")
commission = preflight_result.estimated_commission or 0
bpr = preflight_result.buying_power_requirement or 0
print(f"  Commission: ${commission:.2f}")
print(f"  Buying Power Required: ${bpr:.2f}")

print("\n" + "="*70)
```

> **Market session.** `PreflightMultiLegRequest` takes an optional `equity_market_session` (`EquityMarketSession.CORE`, `EXTENDED` or `TWENTY_FOUR_HOURS`), the same field single-leg requests have. It's left out of the request when not set, and the server then uses `CORE`. The SDK doesn't restrict which sessions a strategy may use; the API decides (extended-hours options aren't available yet).
>
> ```python
> from public_api_sdk import EquityMarketSession
>
> preflight_multi = PreflightMultiLegRequest(
>     ...,  # as above
>     equity_market_session=EquityMarketSession.EXTENDED,
> )
> ```
>
> `MultilegOrderRequest` (placement) doesn't have this field: the API's multi-leg order body doesn't list it.

##### Vertical Spread Preflight (OSI-direct)

For each of the four common vertical spread strategies the SDK exposes a dedicated preflight method on the client. Pass the OSI symbols of the two contracts, the contract count, and the limit price — the SDK validates that both legs share an underlying and expiration, that the strikes are ordered correctly for the strategy, and signs the limit price for credit vs. debit before sending.

OSI symbols can be obtained directly from `get_option_chain()` (each `OptionContract` has a `symbol` field in OSI format), or built manually. The format is: symbol padded to 6 characters + `YYMMDD` + `C`/`P` + 8-digit strike (3 implied decimal places). For example, AAPL $190 call expiring 2025-12-19 → `AAPL251219C00190000`.

```python
from decimal import Decimal
from public_api_sdk import TimeInForce

# Bear Call Spread — profits if AAPL stays below $190 at expiry.
# limit_price is the minimum credit you'll accept (always positive).
result = client.preflight_call_credit_spread(
    sell_contract_osi="AAPL251219C00190000",
    buy_contract_osi="AAPL251219C00195000",
    quantity=1,
    limit_price=Decimal("2.50"),
)
print(f"Estimated credit: ${abs(result.estimated_cost or 0):.2f}")
print(f"Buying power required: ${result.buying_power_requirement or 0:.2f}")

# Bull Call Spread — profits if AAPL rises above $200 at expiry.
# limit_price is the maximum debit you'll pay (positive).
result = client.preflight_call_debit_spread(
    sell_contract_osi="AAPL251219C00200000",
    buy_contract_osi="AAPL251219C00195000",
    quantity=1,
    limit_price=Decimal("3.00"),
)

# Bull Put Spread — profits if AAPL stays above $185 at expiry.
result = client.preflight_put_credit_spread(
    sell_contract_osi="AAPL251219P00185000",
    buy_contract_osi="AAPL251219P00180000",
    quantity=1,
    limit_price=Decimal("1.20"),
)

# Bear Put Spread — profits if AAPL falls below $185 at expiry.
result = client.preflight_put_debit_spread(
    sell_contract_osi="AAPL251219P00180000",
    buy_contract_osi="AAPL251219P00185000",
    quantity=1,
    limit_price=Decimal("2.10"),
)
```

All four methods accept the same optional kwargs:

- `time_in_force` — `TimeInForce.DAY` (default) or `TimeInForce.GTD`
- `expiration_time` — required when `time_in_force=TimeInForce.GTD`
- `validate_order` — set to `False` for hypothetical "what-if" calculations that don't check buying power / permissions
- `equity_market_session` — `EquityMarketSession.CORE`, `EXTENDED` or `TWENTY_FOUR_HOURS`; omitted when not set (server default `CORE`)
- `account_id` — overrides `default_account_number`

> **Strike-ordering is validated locally before the network call**, so typos and copy-paste errors are caught immediately:
> - **CALL credit** (Bear): `sell_strike < buy_strike`
> - **CALL debit** (Bull): `buy_strike < sell_strike`
> - **PUT credit** (Bull): `sell_strike > buy_strike`
> - **PUT debit** (Bear): `buy_strike > sell_strike`
>
> The SDK also rejects pairs that don't share the same underlying or expiration date — a `ValueError` is raised before any HTTP request is made.

The same four methods exist on `AsyncPublicApiClient`; just `await` them.

##### Vertical Spread Order Placement (OSI-direct)

The same OSI-direct convenience shape is available for submitting live multi-leg spread orders. These methods build a `MultilegOrderRequest`, validate the legs locally, sign credit/debit limit prices the same way as preflight, and call `place_multileg_order()`.

```python
from decimal import Decimal

# Bear Call Spread — submits a live order.
# order_id is optional; pass one when you want explicit idempotency control.
new_order = client.place_call_credit_spread(
    sell_contract_osi="AAPL251219C00190000",
    buy_contract_osi="AAPL251219C00195000",
    quantity=1,
    limit_price=Decimal("2.50"),
)
print(f"Order placed: {new_order.order_id}")

new_order = client.place_call_debit_spread(
    sell_contract_osi="AAPL251219C00200000",
    buy_contract_osi="AAPL251219C00195000",
    quantity=1,
    limit_price=Decimal("3.00"),
)

new_order = client.place_put_credit_spread(
    sell_contract_osi="AAPL251219P00185000",
    buy_contract_osi="AAPL251219P00180000",
    quantity=1,
    limit_price=Decimal("1.20"),
)

new_order = client.place_put_debit_spread(
    sell_contract_osi="AAPL251219P00180000",
    buy_contract_osi="AAPL251219P00185000",
    quantity=1,
    limit_price=Decimal("2.10"),
)
```

All four placement methods accept the same optional kwargs:

- `order_id` — optional UUID idempotency key; generated automatically if omitted
- `time_in_force` — `TimeInForce.DAY` (default) or `TimeInForce.GTD`
- `expiration_time` — required when `time_in_force=TimeInForce.GTD`
- `account_id` — overrides `default_account_number`

The same four methods exist on `AsyncPublicApiClient`; just `await` them.

##### Strategy Preflight Helpers (strikes-based)

For an alternative interface that takes strikes + symbol instead of pre-built OSI symbols, the SDK provides high-level helpers on `client.strategy_preflight` that build the multi-leg request for you — no OSI symbols or leg wiring required.

**CALL credit spread (Bear Call Spread)** — profits if the underlying stays *below* the sell strike at expiry.

```python
from decimal import Decimal
from public_api_sdk import OptionType, TimeInForce

result = client.strategy_preflight.credit_spread(
    symbol="AAPL",
    option_type=OptionType.CALL,
    expiration_date="2025-12-19",
    sell_strike=Decimal("195"),   # sell_strike < buy_strike for calls
    buy_strike=Decimal("200"),
    quantity=1,
    limit_price=Decimal("1.50"),  # minimum credit to accept (positive value)
)
cost = float(result.estimated_cost or 0)
bpr = result.buying_power_requirement or 0
print(f"Estimated credit: ${abs(cost):.2f}")
print(f"Buying power required: ${bpr:.2f}")
```

**PUT credit spread (Bull Put Spread)** — profits if the underlying stays *above* the sell strike at expiry.

```python
result = client.strategy_preflight.credit_spread(
    symbol="AAPL",
    option_type=OptionType.PUT,
    expiration_date="2025-12-19",
    sell_strike=Decimal("185"),   # sell_strike > buy_strike for puts
    buy_strike=Decimal("180"),
    quantity=1,
    limit_price=Decimal("1.50"),
)
```

**CALL debit spread (Bull Call Spread)** — profits if the underlying rises *above* the sell strike at expiry.

```python
result = client.strategy_preflight.debit_spread(
    symbol="AAPL",
    option_type=OptionType.CALL,
    expiration_date="2025-12-19",
    buy_strike=Decimal("195"),    # buy_strike < sell_strike for calls
    sell_strike=Decimal("200"),
    quantity=1,
    limit_price=Decimal("2.50"),  # maximum debit to pay (positive value)
)
cost = float(result.estimated_cost)
print(f"Estimated debit: ${cost:.2f}")
```

**PUT debit spread (Bear Put Spread)** — profits if the underlying falls *below* the sell strike at expiry.

```python
result = client.strategy_preflight.debit_spread(
    symbol="AAPL",
    option_type=OptionType.PUT,
    expiration_date="2025-12-19",
    buy_strike=Decimal("185"),    # buy_strike > sell_strike for puts
    sell_strike=Decimal("180"),
    quantity=1,
    limit_price=Decimal("2.50"),
)
```

> **Strike ordering rules** are enforced before the network call:
> - CALL credit / PUT debit: `sell_strike < buy_strike` / `buy_strike > sell_strike`
> - PUT credit / CALL debit: `sell_strike > buy_strike` / `buy_strike < sell_strike`
>
> `limit_price` is always a positive value regardless of strategy direction.
> A `ValueError` with a clear message is raised immediately if any constraint is violated.

See `examples/example_strategy_preflight.py` for a complete runnable example that fetches live quotes and expirations to auto-derive strikes.

#### Place Orders

##### Place Single-Leg Order

Submit a single-leg equity or option order.

```python
from public_api_sdk import (
    OrderRequest,
    OrderInstrument,
    InstrumentType,
    OrderSide,
    OrderType,
    OrderExpirationRequest,
    TimeInForce,
    EquityMarketSession,
)
from decimal import Decimal
import uuid

order_request = OrderRequest(
    order_id=str(uuid.uuid4()),
    instrument=OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
    order_side=OrderSide.BUY,
    order_type=OrderType.LIMIT,
    expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
    quantity=10,
    limit_price=Decimal("227.50"),
    equity_market_session=EquityMarketSession.EXTENDED,  # Optional: CORE or EXTENDED
    # use_margin=False,  # Optional: force cash-only buying power (see note below)
)

new_order = client.place_order(order_request)  # returns a NewOrder
print(f"Order placed with ID: {new_order.order_id}")
```

`place_order` returns a `NewOrder` handle you can use to wait for fills, subscribe to status changes, or cancel — see [Tracking Orders with NewOrder](#tracking-orders-with-neworder) below.

> **Order types.** `OrderType` is `MARKET`, `LIMIT`, `STOP`, `STOP_LIMIT`, `MARKET_ON_CLOSE` or `LIMIT_ON_CLOSE`. Set `limit_price` for `LIMIT`, `STOP_LIMIT` and `LIMIT_ON_CLOSE`, and `stop_price` for `STOP` and `STOP_LIMIT`. The on-close types execute at the closing auction:
>
> ```python
> moc_request = OrderRequest(
>     order_id=str(uuid.uuid4()),
>     instrument=OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
>     order_side=OrderSide.BUY,
>     order_type=OrderType.LIMIT_ON_CLOSE,   # or OrderType.MARKET_ON_CLOSE (no limit_price)
>     expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
>     quantity=10,
>     limit_price=Decimal("227.50"),
> )
> ```

> **Margin vs. cash buying power.** `OrderRequest` accepts an optional `use_margin: bool`. When omitted (or `True`), the order is evaluated against margin buying power where the account allows it. Pass `use_margin=False` to force the order to be evaluated using **cash-only** buying power instead. The same flag is accepted on `MultilegOrderRequest`.

> **Tax-lot selection.** `OrderRequest` (and `PreflightRequest`) accept an optional `tax_lot_matching_instructions: list[GatewayTaxLotMatchingInstruction]` to pick which lots to close. Instructions are only valid for **SELL equity** orders with `open_close_indicator=CLOSE`, on `MARKET` or good-for-day `LIMIT` orders; at most 8 per request, all for the order's symbol, with quantities summing to the order quantity, and only when the tax-lot data was updated today.
>
> ```python
> from public_api_sdk import GatewayTaxLotMatchingInstruction, OpenCloseIndicator
>
> sell_request = OrderRequest(
>     order_id=str(uuid.uuid4()),
>     instrument=OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
>     order_side=OrderSide.SELL,
>     order_type=OrderType.MARKET,
>     expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
>     quantity=Decimal("10"),
>     open_close_indicator=OpenCloseIndicator.CLOSE,
>     tax_lot_matching_instructions=[
>         GatewayTaxLotMatchingInstruction(tax_lot_id="AAPL;2024-01-15;150.00;10", quantity="10"),
>     ],
> )
> ```

##### Place Bracket Order

Attach exit legs to an entry order. Set `order_class` to `BRACKET`, `OCO` or `OTO` and supply `take_profit`, `stop_loss`, or both. The exit legs are placed automatically when the entry fills.

```python
from public_api_sdk import (
    OrderRequest,
    OrderInstrument,
    InstrumentType,
    OrderSide,
    OrderType,
    OrderExpirationRequest,
    TimeInForce,
    OrderClass,
    TakeProfit,
    StopLoss,
)
from decimal import Decimal
import uuid

bracket_request = OrderRequest(
    order_id=str(uuid.uuid4()),
    instrument=OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
    order_side=OrderSide.BUY,
    order_type=OrderType.LIMIT,
    expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
    quantity=Decimal("10"),
    limit_price=Decimal("227.50"),
    order_class=OrderClass.BRACKET,
    take_profit=TakeProfit(limit_price=Decimal("245.00")),
    stop_loss=StopLoss(stop_price=Decimal("210.00")),
)

entry = client.place_order(bracket_request)
print(f"Bracket entry order: {entry.order_id}")
```

`place_order` returns a `NewOrder` for the **entry** order. Once the bracket exists, every order in it — entry and exits — reports the entry's order ID as its `bracket_id`, so you can group them when listing orders:

```python
orders = client.get_orders()
legs = [o for o in orders.orders if o.bracket_id == entry.order_id]
```

`bracket_id` is `None` on standalone orders.

**Order classes**

| Class | Meaning |
|---|---|
| `SIMPLE` (or omitted) | Standalone order — no exit legs. |
| `BRACKET` | Entry with take-profit and/or stop-loss exits. |
| `OCO` | One-cancels-other exits; the entry must be a `LIMIT` order. |
| `OTO` | One-triggers-other — the entry triggers the attached exit. |

**Exit legs**

- `TakeProfit(limit_price=...)` — placed as a `LIMIT` order on the opposite side of the entry.
- `StopLoss(stop_price=...)` — placed as a `STOP` order.
- `StopLoss(stop_price=..., limit_price=...)` — placed as a `STOP_LIMIT` order.

**Constraints.** The SDK validates these before the request leaves your process:

- `take_profit` / `stop_loss` require a bracket `order_class`, and a bracket `order_class` requires at least one of them.
- Equities and options only — not crypto or bonds.
- Whole-share `quantity`; `amount` (notional) is not supported.
- The CORE market session — omit `equity_market_session` or set it to `CORE`.
- The entry `order_type` must be `LIMIT` or `MARKET`, and `LIMIT` only for `OCO`.

> **Replacing bracket legs.** The entry order cannot be replaced. The closing legs accept `limit_price` and `stop_price` replacements only — resubmit `quantity`, `order_type` and `expiration` unchanged. See [Cancel and Replace Order](#cancel-and-replace-order).

##### Place Short Order

Submit a quantity-based equity short-sale order. The SDK sets the API-required short intent for you: `orderSide=SELL` and `openCloseIndicator=OPEN`. Notional short orders are not supported. Use `preflight_short_order()` first when you want borrow, uptick-rule, and margin diagnostics before sending the live order.

```python
short_order = client.place_short_order(
    symbol="AAPL",
    quantity=Decimal("10"),
    order_type=OrderType.LIMIT,
    limit_price=Decimal("227.50"),
    equity_market_session=EquityMarketSession.CORE,
)

print(f"Short order placed: {short_order.order_id}")
```

Pass `order_id` when you want explicit idempotency control; otherwise the SDK generates a UUIDv4. The same helper exists on `AsyncPublicApiClient`; just `await` it.

##### Flatten and Go Short

> **Experimental:** Use this helper with caution. It sends two separate orders
> and is not an atomic exchange operation. Market conditions may change between
> the flatten fill and the short entry.

If you may already be long a symbol, use `flatten_and_go_short()` to avoid sending one oversized sell order. The helper places a market sell-to-close order for the current long quantity, waits for that flatten order to fill, re-fetches the portfolio to confirm no long position remains, and only then places the short order.

```python
result = client.flatten_and_go_short(
    symbol="AAPL",
    short_quantity=Decimal("200"),
    order_type=OrderType.LIMIT,
    limit_price=Decimal("227.50"),
    flatten_timeout=60,
)

if result.flatten_order:
    print(f"Flattened long position with order: {result.flatten_order.order_id}")
print(f"Short order placed: {result.short_order.order_id}")
```

This is a two-order workflow, not an atomic exchange operation. If the flatten order does not fill before `flatten_timeout`, or if the refreshed portfolio still shows a long position after the fill, the short order is not placed. The same helper exists on `AsyncPublicApiClient`; just `await` it.

##### Place Multi-Leg Order

Submit a multi-leg option strategy order.

```python
from datetime import datetime, timezone
from decimal import Decimal
from public_api_sdk import (
    MultilegOrderRequest,
    OrderLegRequest,
    LegInstrument,
    LegInstrumentType,
    OrderSide,
    OrderType,
    OpenCloseIndicator,
    OrderExpirationRequest,
    TimeInForce,
)
import uuid

multileg_order = MultilegOrderRequest(
    order_id=str(uuid.uuid4()),
    quantity=1,
    type=OrderType.LIMIT,
    limit_price=Decimal("3.45"),
    expiration=OrderExpirationRequest(
        time_in_force=TimeInForce.GTD,
        expiration_time=datetime(2025, 10, 31, tzinfo=timezone.utc)
    ),
    legs=[
        OrderLegRequest(
            instrument=LegInstrument(
                symbol="AAPL251024C00110000",
                type=LegInstrumentType.OPTION
            ),
            side=OrderSide.SELL,
            open_close_indicator=OpenCloseIndicator.OPEN,
            ratio_quantity=1
        ),
        OrderLegRequest(
            instrument=LegInstrument(
                symbol="AAPL251024C00120000",
                type=LegInstrumentType.OPTION
            ),
            side=OrderSide.BUY,
            open_close_indicator=OpenCloseIndicator.OPEN,
            ratio_quantity=1
        )
    ]
)

multileg_response = client.place_multileg_order(multileg_order)
print(f"Multi-leg order placed: {multileg_response.order_id}")
```

#### Tracking Orders with NewOrder

Every placement method on the sync client (`place_order`, `place_multileg_order`, the spread helpers, `place_short_order`, and `cancel_and_replace_order`) returns a `NewOrder` — a live handle on the submitted order.

All the wait helpers below tolerate the brief window right after placement where the API hasn't indexed the new order yet (`get_order` returns 404 for a second or two) — you can call them immediately after placing.

##### Waiting for a fill

```python
from public_api_sdk import WaitTimeoutError

try:
    # Poll until filled; raises WaitTimeoutError after 60 seconds
    filled = new_order.wait_for_fill(timeout=60)
    print(f"Filled at ${filled.average_price}")
except WaitTimeoutError as e:
    # e.current_order holds the last-seen order state (may be partially filled)
    print("Order not filled within 60 seconds")
    new_order.cancel()
```

Pass `on_partial_fill` to observe partial fills while waiting:

```python
def on_partial(order):
    print(f"Partial fill: {order.filled_quantity} shares so far")

filled = new_order.wait_for_fill(timeout=60, on_partial_fill=on_partial)
```

##### Waiting for any terminal status

```python
# FILLED, CANCELLED, REJECTED, EXPIRED, or REPLACED
result = new_order.wait_for_terminal_status(timeout=120)
print(f"Final status: {result.status}")
```

You can also wait for a specific status (or list of statuses) with `wait_for_status`:

```python
from public_api_sdk import OrderStatus

order = new_order.wait_for_status(OrderStatus.FILLED, timeout=60, polling_interval=1.0)
```

##### Status update subscriptions

```python
def on_order_update(update):
    print(f"{update.old_status} -> {update.new_status}")

subscription_id = new_order.subscribe_updates(on_order_update)

# ... later
new_order.unsubscribe()
```

`subscribe_updates` polls the REST API for one order. To get every change of every order in an account pushed to you, including orders placed in the app, use the [order & trade stream](#order--trade-stream-websocket).

##### Checking status and cancelling

```python
status = new_order.get_status()     # just the OrderStatus
details = new_order.get_details()   # full Order: fills, prices, timestamps

new_order.cancel()                  # cancellation is asynchronous — confirm it:
new_order.wait_for_status(OrderStatus.CANCELLED, timeout=10)
```

The async client's counterpart is [`AsyncNewOrder`](#order-placement-and-tracking), which exposes the same helpers as coroutines.

#### Get Order Status

Retrieve the status and details of a specific order. `get_order` returns an `OrderV2` (a subclass of `Order`), which adds the market session the order ran in, the fill / replace / last-modified timestamps, and the individual trades that filled it. It only covers orders created within the **last 30 days** — older orders return a `NotFoundError`.

```python
order = client.get_order(
    order_id="YOUR_ORDER_ID",
    account_id="YOUR_ACCOUNT"  # optional if default set
)
print(f"Order status: {order.status} in session {order.equity_market_session}")
print(f"Filled at {order.filled_at}, last modified {order.last_modified}")
for trade in order.trades or []:
    # market_identification_code is the execution venue's MIC (e.g. "XNAS"), when reported
    print(f"  {trade.side} {trade.quantity} @ {trade.price} ({trade.timestamp}) {trade.market_identification_code or ''}")
```

> **Deprecated:** `get_order_v2()` — the API removed the dedicated v2 get-order endpoint and `get_order` now returns the same `OrderV2` view. `get_order_v2()` still works as an alias of `get_order()` but emits a `DeprecationWarning` and will be removed in a future release.

#### Search Orders

Search an account's orders by status, creation time, instrument, side, open/close indicator or security type. Returns up to **500 orders** created within the **last 30 days**; every filter is optional.

```python
from datetime import datetime, timedelta, timezone
from public_api_sdk import (
    InstrumentType,
    OrderInstrument,
    OrderSearchRequest,
    OrderSide,
    OrderStatus,
)

# Everything in the 30-day window
orders = client.search_orders()

# Filled AAPL buys from the past week
orders = client.search_orders(
    OrderSearchRequest(
        status=OrderStatus.FILLED,
        side=OrderSide.BUY,
        instruments=[OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY)],
        created_after=datetime.now(timezone.utc) - timedelta(days=7),
    ),
    account_id="YOUR_ACCOUNT",  # optional if default set
)
for order in orders:
    print(f"{order.order_id}: {order.status} {order.filled_quantity} @ {order.average_price}")
```

Orders in responses (`search_orders`, `get_order`, `get_portfolio().orders`) are lenient:

- **Unknown enum values are kept.** An order type, side, time in force, instrument type or open/close indicator the SDK does not know yet comes through as a plain string instead of failing the whole response. Known values are still enum members. Compare with `==` (`order.type == OrderType.LIMIT`), not `.value`, which a plain string doesn't have. `status` and `equity_market_session` still fall back to `UNKNOWN`.
- **Trailing stops.** The trailing stop-loss leg of a bracket comes back as `OrderType.TRAILING_STOP` or `OrderType.TRAILING_STOP_LIMIT`, with `order.trailing_stop` (`type` `AMOUNT` / `PERCENTAGE`, `value`, `limit_offset`) and `order.high_watermark`. A `PERCENTAGE` value is a fraction: `0.05` is 5%. These types are response-only: order requests reject them.

#### Cancel Order

Submit an asynchronous request to cancel an order.

```python
client.cancel_order(
    order_id="YOUR_ORDER_ID",
    account_id="YOUR_ACCOUNT"  # optional if default set
)
# Note: Check order status after to confirm cancellation
```

#### Cancel and Replace Order

Atomically cancel an existing open order and submit a replacement with updated parameters in a single API call.

> **Note:** Cancel-and-replace supports **equity**, **option**, and **crypto (quantity-based) orders**.

> **Bracket orders.** The opening (entry) order of a bracket cannot be replaced. The closing legs — take-profit, stop-loss, and both legs of an `OCO` — accept `limit_price` and `stop_price` replacements only; `quantity`, `order_type` and `expiration` must be resubmitted unchanged. See [Place Bracket Order](#place-bracket-order).

```python
from public_api_sdk import (
    CancelAndReplaceRequest,
    OrderType,
    OrderExpirationRequest,
    TimeInForce,
)
from decimal import Decimal
import uuid

replacement = client.cancel_and_replace_order(
    CancelAndReplaceRequest(
        order_id="EXISTING_ORDER_ID",          # order to cancel
        request_id=str(uuid.uuid4()),          # unique idempotency key
        order_type=OrderType.LIMIT,
        expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
        quantity=Decimal("5"),
        limit_price=Decimal("228.00"),
        # stop_price=Decimal("225.00"),        # required for STOP or STOP_LIMIT
    ),
    account_id="YOUR_ACCOUNT"                  # optional if default set
)
print(f"Replacement order ID: {replacement.order_id}")
```

To replace an order for a specific notional value instead of a share quantity,
pass `amount` in place of `quantity` — the two are mutually exclusive:

```python
replacement = client.cancel_and_replace_order(
    CancelAndReplaceRequest(
        order_id="EXISTING_ORDER_ID",
        request_id=str(uuid.uuid4()),
        order_type=OrderType.MARKET,
        expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
        amount=Decimal("500.00"),              # notional dollar amount
    ),
)
```

The returned `NewOrder` (or `AsyncNewOrder` for the async client) can be used to track the replacement order's status exactly like a freshly placed order:

```python
# Sync: poll until filled
filled = replacement.wait_for_fill(timeout=60)
print(f"Filled at ${filled.average_price}")

# Sync: get current status
details = replacement.get_status()
print(f"Status: {details.status}")
```


### Price Subscription

#### Basic Usage

```python
from public_api_sdk import (
    PublicApiClient,
    PublicApiClientConfiguration,
    ApiKeyAuthConfig,
    OrderInstrument,
    InstrumentType,
    PriceChange,
    SubscriptionConfig,
)

# initialize client
client = PublicApiClient(
    ApiKeyAuthConfig(api_secret_key="YOUR_KEY"),
    config=PublicApiClientConfiguration(default_account_number="YOUR_ACCOUNT"),
)

# define callback
def on_price_change(price_change: PriceChange):
    print(f"{price_change.instrument.symbol}: "
          f"{price_change.old_quote.last} -> {price_change.new_quote.last}")

instruments = [
    OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
    OrderInstrument(symbol="GOOGL", type=InstrumentType.EQUITY),
]

subscription_id = client.price_stream.subscribe(
    instruments=instruments,
    callback=on_price_change,
    config=SubscriptionConfig(polling_frequency_seconds=2.0)
)

# ...

# unsubscribe
client.price_stream.unsubscribe(subscription_id)
```

#### Async Callbacks

```python
async def async_price_handler(price_change: PriceChange):
    # Async processing
    await process_price_change(price_change)

client.price_stream.subscribe(
    instruments=instruments,
    callback=async_price_handler  # Async callbacks are automatically detected
)
```

#### Subscription Management

```python
# update polling frequency
client.price_stream.set_polling_frequency(subscription_id, 5.0)

# pause a subscription without cancelling it, then resume later
client.price_stream.pause(subscription_id)
client.price_stream.resume(subscription_id)

# inspect a subscription's current settings
info = client.price_stream.get_subscription_info(subscription_id)
if info:
    print(f"Polling every {info.polling_frequency}s")

# get all active subscriptions
active = client.price_stream.get_active_subscriptions()

# unsubscribe all
client.price_stream.unsubscribe_all()
```

#### Custom Configuration

```python
config = SubscriptionConfig(
    polling_frequency_seconds=1.0,  # poll every second
    retry_on_error=True,            # retry on API errors
    max_retries=5,                  # maximum retry attempts
    exponential_backoff=True        # use exponential backoff for retries
)

subscription_id = client.price_stream.subscribe(
    instruments=instruments,
    callback=on_price_change,
    config=config
)
```

### Order & Trade Stream (WebSocket)

`client.stream()` opens one WebSocket that pushes your orders and trades as they change, instead of polling. It uses the same access token as the REST calls.

> **Upgrading from 0.2.0:** on 2026-11-15 the API changed the stream's frame format (the order or trade moved from `payload` to `data`). 0.2.0 can't read the new frames: its stream stays connected but delivers no order or trade events. Upgrade to 0.2.1 or later. No code changes are needed: events still expose `event.order` and `event.trade`.

- **`order` channel** — an `OrderUpdateEvent` every time an order changes (accepted, partially filled, filled, cancelled, rejected, expired, replaced). `event.order` is a `StreamOrder`: the **complete** order after the change, with a `version` that increases with every change.
- **`trade` channel** — a `TradeEvent` for every execution (fill). `event.trade` is a `StreamTrade` with status `NEW`, sent again with the same `trade_id` and status `CANCELLED` if the trade is taken back.

Each frame carries the order or trade in its `data` field, with prices and quantities as decimal strings:

```json
{"channel": "order", "type": "ORDER_UPDATE", "data": {"orderId": "...", "status": "FILLED", "averagePrice": "150.10500000", "fees": "0.00", "version": 2, "...": "..."}, "timestamp": "..."}
{"channel": "trade", "type": "TRADE", "data": {"tradeId": "...", "price": "150.10500000", "marketIdentificationCode": "JNST", "fees": "0.00", "...": "..."}, "timestamp": "..."}
```

The SDK parses these for you into `event.order` and `event.trade`. Frames in the older `payload` format are still read.

The stream runs on a background thread, sends a heartbeat every 60 seconds, and reconnects with backoff whenever the connection closes (the server closes connections after 10 idle minutes and after 2 hours at the latest).

```python
from public_api_sdk import OrderStatus, StreamChannel

def on_connect(event):
    # Nothing is replayed after a disconnect, so (re)load the current state
    # here: it runs on the first connect and after every reconnect, before
    # that connection's events are delivered.
    open_orders = client.get_portfolio().orders
    print("connected" if not event.is_reconnect else "reconnected", len(open_orders))

def on_order(event):
    order = event.order
    print(order.account_number, order.order_id, order.status, order.filled_quantity)
    if order.status == OrderStatus.FILLED:
        print(f"filled at {order.average_price}")

def on_trade(event):
    trade = event.trade
    print(trade.trade_id, trade.status, trade.side, trade.quantity, "@", trade.price)

stream = client.stream(
    on_order=on_order,
    on_trade=on_trade,
    on_connect=on_connect,
    on_disconnect=lambda e: print("disconnected:", e.reason, "retry in", e.reconnect_in),
    on_error=lambda err: print("stream stopped:", err),
)

# ... later
stream.close()   # also done by client.close()
```

Options:

```python
client.stream(
    accounts="*",                      # default: the default account, or "*" (all accounts) without one
    channels=[StreamChannel.ORDER],    # default: order and trade
    ping_interval=60.0,                # seconds between heartbeats
    max_reconnect_attempts=None,       # None retries forever; otherwise give up with StreamError
    deduplicate=True,                  # drop stale order versions and repeated trade frames
    start=True,                        # False: call stream.start() yourself
)

stream.wait()          # block until the stream stops; raises the error that stopped it
with client.stream(on_order=on_order) as stream:
    ...                # closed on exit
```

Things to know:

- **At-most-once delivery, no replay.** Events sent while you are disconnected are lost. Load state from the REST API in `on_connect` (`get_portfolio()` for open orders, `search_orders()` for recent orders and their trades).
- **Repeats are dropped for you.** After a restart on the server, old events can be sent again; with `deduplicate=True` (the default) an order event is delivered only if its `version` is newer than the last one delivered, and a trade event only if its status is new for that `trade_id`.
- **Callbacks run on the stream's thread.** A slow callback delays the next event but loses nothing. An exception in a callback is logged and does not stop the stream.
- **Fatal handshake errors stop the stream.** `400` (bad account number or channel) and `403` (account not yours) raise `StreamHandshakeError` through `on_error` / `stream.wait()`. A `401` is retried once with a fresh token. `429` (more than 5 connections for an account) and `5xx` are retried with backoff.
- **Accounts are fixed per connection.** `"*"` means the accounts you own when connecting; open a new stream to include an account opened later.
- **Unknown values are kept.** New enum values (for example an order type the SDK does not know yet) come through as plain strings instead of failing, and new event types are ignored.
- The streamed order is not the REST `Order`: it adds `version`, `account_number`, `effective`, `editable`, `cancellable`, `trailing_stop` and `session` (`CORE` / `EXTENDED` / `TWENTY_FOUR_HOURS`), and has no `trades`. Prices and quantities are `Decimal`.
- **Connection limits.** An account can have 5 open connections at a time, across all your programs. A stream holds one until `stream.close()` or `client.close()`.

#### Stream Events

| Event | Delivered to | Fields |
|-------|--------------|--------|
| `OrderUpdateEvent` | `on_order` | `order` (`StreamOrder`), `timestamp` (when the frame was sent), `channel`, `type` |
| `TradeEvent` | `on_trade` | `trade` (`StreamTrade`), `timestamp` (when the frame was sent), `channel`, `type` |
| `StreamConnectedEvent` | `on_connect` | `account_ids`, `channels`, `is_reconnect`, `connected_at` |
| `StreamDisconnectedEvent` | `on_disconnect` | `close_code`, `reason`, `status_code` (of a rejected handshake), `will_reconnect`, `reconnect_in` (seconds) |

A `StreamDisconnectedEvent` is routine: the server closes connections on a schedule and the stream reconnects. Only `will_reconnect=False` means the stream has stopped.

**`StreamOrder`** (`event.order`)

| Field | Type | Notes |
|-------|------|-------|
| `order_id`, `account_number` | `str` | |
| `version` | `int` | Increases with every change of the order |
| `instrument` | `StreamInstrument` | `symbol` (plain, e.g. `BTC`) and `type` |
| `type`, `side`, `status` | `OrderType`, `OrderSide`, `OrderStatus` | |
| `quantity` / `notional_value` | `Decimal` | One of the two, depending on how the order was placed |
| `filled_quantity`, `average_price` | `Decimal` | |
| `fees`, `commission`, `rebate` | `Decimal` | Charged/paid on the order's executions so far |
| `limit_price`, `stop_price` | `Decimal` | |
| `trailing_stop`, `high_watermark` | `StreamTrailingStop` (same model as `TrailingStop`), `Decimal` | Trailing stop orders: `type` (`AMOUNT` / `PERCENTAGE`), `value`, `limit_offset` |
| `expiration` | `StreamOrderExpiration` | `time_in_force`, `expiration_time` (for `GTD`) |
| `session` | `EquityMarketSession` | Equity orders |
| `open_close_indicator` | `OpenCloseIndicator` | Option orders |
| `legs` | `List[StreamOrderLeg]` | Multi-leg orders: `instrument`, `side`, `open_close_indicator`, `ratio_quantity` |
| `bracket_id` | `str` | Bracket orders: the `order_id` of the entry order |
| `reject_reason` | `str` | |
| `effective` | `bool` | `False` while the order waits for another one to fill, like a bracket's exits before the entry fills |
| `editable`, `cancellable` | `bool` | |
| `created_at`, `last_modified`, `edited_at` | `datetime` | |
| `is_final` | `bool` (property) | `True` once the order is filled, cancelled, rejected or expired |

Everything except `order_id`, `account_number`, `version`, `instrument`, `type`, `side` and `status` can be `None`.

**`StreamTrade`** (`event.trade`)

| Field | Type | Notes |
|-------|------|-------|
| `trade_id`, `account_number` | `str` | |
| `order_id` | `Optional[str]` | `None` for trades without an order, like allocations |
| `original_trade_id` | `Optional[str]` | The trade this one corrects, if it is a correction |
| `status` | `TradeStatus` | `NEW` or `CANCELLED` (the trade did not happen: reverse its effect) |
| `instrument` | `StreamInstrument` | `symbol` and `type` |
| `side`, `quantity`, `price` | `OrderSide`, `Decimal`, `Decimal` | `price` is per share or contract |
| `timestamp` | `datetime` | When the trade happened |
| `market_identification_code` | `Optional[str]` | ISO 10383 MIC of the venue, if reported |
| `fees`, `commission`, `rebate` | `Optional[Decimal]` | Charged/paid on this trade |

An order event and the trade event of the same fill can arrive in either order.

#### The Stream Object

| Member | Description |
|--------|-------------|
| `start()` | Start connecting. Only needed with `start=False`; a closed stream cannot be restarted |
| `close(timeout=10.0)` | Close the connection and stop the thread. Safe to call twice and from a callback |
| `wait(timeout=None)` | Block until the stream stops. Returns `False` on timeout; raises the `StreamError` that stopped it |
| `is_running` | `True` from `start()` until the stream stops (including while reconnecting) |
| `is_connected` | `True` while a connection is open |
| `error` | The error that stopped the stream, or `None` |
| `account_ids`, `channels`, `url` | What the stream is subscribed to |


## Async Client

`AsyncPublicApiClient` mirrors every method on the sync `PublicApiClient` — the difference is that all API calls are coroutines that must be `await`ed, and the price subscription API is fully async-native.

### Configuration

```python
from public_api_sdk import (
    AsyncPublicApiClient,
    AsyncPublicApiClientConfiguration,
    ApiKeyAuthConfig,
)

config = AsyncPublicApiClientConfiguration(
    default_account_number="INSERT_ACCOUNT_NUMBER",  # optional default account
)

client = AsyncPublicApiClient(
    auth_config=ApiKeyAuthConfig(api_secret_key="INSERT_API_SECRET_KEY"),
    config=config,
)
```

> **Token acquisition is lazy.** No network call is made in `__init__`. The first `await`ed API call fetches a token and stores it for subsequent requests.

### Context Manager

The recommended way to use the async client is with `async with`. Resources are released automatically whether the block exits normally or via an exception.

```python
async with AsyncPublicApiClient(auth_config=..., config=...) as client:
    accounts = await client.get_accounts()
    # subscriptions cancelled + HTTP client closed on exit
```

You can also manage the lifecycle manually if needed:

```python
client = AsyncPublicApiClient(auth_config=..., config=...)
try:
    accounts = await client.get_accounts()
finally:
    await client.close()  # cancels subscriptions and closes HTTP connection
```

### Concurrent Requests with asyncio.gather

Because every method is a coroutine, you can fire multiple independent requests simultaneously:

```python
import asyncio

accounts, portfolio, quotes = await asyncio.gather(
    client.get_accounts(),
    client.get_portfolio(),
    client.get_quotes([OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY)]),
)
```

### Account & Portfolio

All account and portfolio methods work identically to the sync client — just `await` them.

```python
# Get all accounts
accounts = await client.get_accounts()

# Portfolio snapshot
portfolio = await client.get_portfolio()                        # uses default account
portfolio = await client.get_portfolio(account_id="ACC123")    # explicit account

# Paginated history
from public_api_sdk import HistoryRequest

history = await client.get_history(HistoryRequest(page_size=10))
print(f"Transactions: {len(history.transactions)}")
```

### Market Data

```python
from public_api_sdk import OrderInstrument, InstrumentType

# One-off quotes
quotes = await client.get_quotes([
    OrderInstrument(symbol="MSFT", type=InstrumentType.EQUITY),
    OrderInstrument(symbol="NVDA", type=InstrumentType.EQUITY),
])

# Instrument details
instrument = await client.get_instrument("AAPL", InstrumentType.EQUITY)

# All tradeable instruments
from public_api_sdk import InstrumentsRequest, TradingPermission

instruments = await client.get_all_instruments(
    InstrumentsRequest(type_filter=[InstrumentType.EQUITY], trading_filter=[TradingPermission.BUY_AND_SELL])
)
```

#### Historic Bar Data (Async)

`get_bars` is a coroutine on the async client — `await` it directly, or use `asyncio.gather` to fetch multiple symbols concurrently:

```python
from public_api_sdk import (
    BarAggregation,
    BarPeriod,
    EventContractBarPeriod,
    EventSummaryRequest,
    InstrumentType,
)

# Single symbol (defaults to EQUITY)
bars = await client.get_bars("AAPL", BarPeriod.YEAR)

# With aggregation override
bars = await client.get_bars("AAPL", BarPeriod.DAY, aggregation=BarAggregation.FIVE_MINUTES)

# Recently listed asset — pass ipo_date to get a finer post-IPO aggregation
# plus bars.leading_fill describing the flat pre-IPO lead-in
bars = await client.get_bars("NEWCO", BarPeriod.YEAR, ipo_date="2026-07-20")

# Crypto / options / indices via instrument_type
btc_bars = await client.get_bars(
    "BTC",
    BarPeriod.YTD,
    instrument_type=InstrumentType.CRYPTO,
    aggregation=BarAggregation.ONE_HOUR,
)

# Event contracts of one event (up to 8 symbols, prices 0.00–1.00)
charts = await client.get_event_contract_bars(
    "KALSHI.KXBALANCESHEET-EO26-EVENT",
    EventContractBarPeriod.DAY,
    ["KALSHI.KXBALANCESHEET-EO26-6.6.Y-EVENTCONTRACT"],
)

# Event-contract discovery
categories = await client.get_event_categories()
page = await client.get_event_summary(EventSummaryRequest(category="Economics"))
details = await client.get_event_details(page.content[0].event_symbol)

# Recurring markets (15-minute windows)
event = await client.wait_for_current_event("KXBTC15M")
outcome = (await client.get_event_details(event.event_symbol)).outcome
order = await client.buy_event_contract(outcome.yes, quantity=1)
result = await client.wait_for_settlement(event.event_symbol)

# Multiple symbols concurrently
aapl_bars, msft_bars = await asyncio.gather(
    client.get_bars("AAPL", BarPeriod.YEAR),
    client.get_bars("MSFT", BarPeriod.YEAR),
)
for bar in aapl_bars.regular_market.bars:
    print(f"  {bar.timestamp}  O={bar.open}  C={bar.close}  V={bar.volume}")
```

### Order Placement and Tracking

`place_order` and `place_multileg_order` return an `AsyncNewOrder`, which exposes async helpers for polling and subscribing to status changes.

```python
import uuid
from decimal import Decimal
from public_api_sdk import (
    OrderRequest, OrderInstrument, InstrumentType,
    OrderSide, OrderType, OrderExpirationRequest, TimeInForce,
)

order = await client.place_order(
    OrderRequest(
        order_id=str(uuid.uuid4()),
        instrument=OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
        order_side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
        quantity=Decimal("10"),
        limit_price=Decimal("227.50"),
    )
)
print(f"Placed: {order.order_id}")
```

#### AsyncNewOrder — waiting for a fill

```python
from public_api_sdk import WaitTimeoutError

try:
    # Poll until filled; raises WaitTimeoutError after 60 seconds
    filled = await order.wait_for_fill(timeout=60)
    print(f"Filled at ${filled.average_price}")
except WaitTimeoutError:
    print("Order not filled within 60 seconds")
    await order.cancel()
```

#### AsyncNewOrder — waiting for any terminal status

```python
# FILLED, CANCELLED, REJECTED, EXPIRED, or REPLACED
result = await order.wait_for_terminal_status(timeout=120)
print(f"Final status: {result.status}")
```

#### AsyncNewOrder — status update subscriptions

```python
async def on_order_update(update):
    print(f"{update.old_status} -> {update.new_status}")

await order.subscribe_updates(on_order_update)

# ... later
await order.unsubscribe()
```

This polls one order. For pushed updates of every order in an account, see the [async order & trade stream](#async-order--trade-stream).

#### Get and Cancel Orders

```python
# Get current status
order_details = await client.get_order(order_id="ORDER-ID")
print(f"Status: {order_details.status}")

# Cancel
await client.cancel_order(order_id="ORDER-ID")

# get_order returns OrderV2 — market session, fill/replace timestamps and trades (last 30 days only)
print(f"{order_details.status}: {len(order_details.trades or [])} trade(s)")

# Search orders (up to 500, last 30 days; all filters optional)
filled = await client.search_orders(OrderSearchRequest(status=OrderStatus.FILLED))
```

#### Cancel and Replace Order (Async)

Atomically cancel an existing open order and submit a replacement.

> **Note:** Cancel-and-replace currently supports **crypto (quantity-based) orders** and **options orders** only. Equity order support is coming soon.

```python
from public_api_sdk import (
    CancelAndReplaceRequest,
    OrderType,
    OrderExpirationRequest,
    TimeInForce,
)
from decimal import Decimal
import uuid

replacement = await client.cancel_and_replace_order(
    CancelAndReplaceRequest(
        order_id="EXISTING_ORDER_ID",
        request_id=str(uuid.uuid4()),
        order_type=OrderType.LIMIT,
        expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
        quantity=Decimal("5"),
        limit_price=Decimal("228.00"),
    )
)
print(f"Replacement order ID: {replacement.order_id}")

# Track the replacement the same way as any placed order
filled = await replacement.wait_for_fill(timeout=60)
print(f"Filled at ${filled.average_price}")
```

### Async Price Subscriptions

The async client exposes `client.price_stream`, an `AsyncPriceStream` instance backed by per-subscription `asyncio.Task`s. No background threads are used.

#### Subscribe

```python
from public_api_sdk import PriceChange, SubscriptionConfig, OrderInstrument, InstrumentType

async def on_price_change(change: PriceChange) -> None:
    symbol = change.instrument.symbol
    print(f"{symbol}: ${change.new_quote.last}  (bid=${change.new_quote.bid}, ask=${change.new_quote.ask})")

sub_id = await client.price_stream.subscribe(
    instruments=[
        OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
    ],
    callback=on_price_change,
    config=SubscriptionConfig(polling_frequency_seconds=1.0),
)
```

Callbacks can be sync (`def`) or async (`async def`) — both are detected automatically.

#### Independent subscriptions per symbol

Create one subscription per instrument to control each one independently:

```python
msft_sub = await client.price_stream.subscribe(
    instruments=[OrderInstrument(symbol="MSFT", type=InstrumentType.EQUITY)],
    callback=on_msft_change,
    config=SubscriptionConfig(polling_frequency_seconds=1.0),
)

nvda_sub = await client.price_stream.subscribe(
    instruments=[OrderInstrument(symbol="NVDA", type=InstrumentType.EQUITY)],
    callback=on_nvda_change,
    config=SubscriptionConfig(polling_frequency_seconds=1.0),
)
```

#### Pause, Resume, and Retune

```python
# Pause one subscription without cancelling it
client.price_stream.pause(nvda_sub)

await asyncio.sleep(5)

# Resume it
client.price_stream.resume(nvda_sub)

# Slow down polling without re-subscribing (valid range: 0.1 – 60 seconds)
client.price_stream.set_polling_frequency(msft_sub, 3.0)
```

#### Inspect active subscriptions

```python
active_ids = client.price_stream.get_active_subscriptions()

info = client.price_stream.get_subscription_info(msft_sub)
if info:
    print(f"MSFT polling every {info.polling_frequency}s")
```

#### Unsubscribe

```python
# Cancel a single subscription
await client.price_stream.unsubscribe(msft_sub)

# Cancel all at once (also called automatically by the context manager)
await client.price_stream.unsubscribe_all()
```

### Async Order & Trade Stream

`client.stream()` on the async client returns an `AsyncAccountStream` to iterate. The connection runs as a task in your event loop. Besides `OrderUpdateEvent` and `TradeEvent`, the iterator yields a `StreamConnectedEvent` on every connect (the place to load state, since nothing is replayed) and a `StreamDisconnectedEvent` when a connection ends; it reconnects on its own. Events that arrive while you handle one are queued, not lost.

```python
from public_api_sdk import (
    OrderUpdateEvent,
    StreamConnectedEvent,
    StreamDisconnectedEvent,
    StreamError,
    TradeEvent,
)

async with client.stream() as stream:          # order and trade channels
    try:
        async for event in stream:
            if isinstance(event, StreamConnectedEvent):
                portfolio = await client.get_portfolio()   # reload state on every (re)connect
            elif isinstance(event, OrderUpdateEvent):
                print(event.order.order_id, event.order.status, event.order.version)
            elif isinstance(event, TradeEvent):
                print(event.trade.trade_id, event.trade.status, event.trade.price)
            elif isinstance(event, StreamDisconnectedEvent):
                print("disconnected:", event.reason)
    except StreamError as err:
        print("stream stopped:", err)             # e.g. 403, or max_reconnect_attempts exhausted
```

It takes the same `accounts`, `channels`, `ping_interval`, `max_reconnect_attempts` and `deduplicate` arguments as the sync stream. Iteration ends after `await stream.close()`; `await client.close()` closes open streams.

The events and their fields are the same as for the sync stream (see [Stream Events](#stream-events)). The stream connects on `async with` or on the first iteration; without `async with`, call `await stream.close()` yourself. It has the same `is_running`, `is_connected` and `error` properties, and a fatal error is raised from the iteration as a `StreamError`.

### Preflight Calculations (Async)

```python
from public_api_sdk import (
    PreflightRequest,
    OrderInstrument,
    InstrumentType,
    OrderSide,
    OrderType,
    OrderExpirationRequest,
    TimeInForce,
)
from decimal import Decimal

preflight = await client.perform_preflight_calculation(
    PreflightRequest(
        instrument=OrderInstrument(symbol="AAPL", type=InstrumentType.EQUITY),
        order_side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
        quantity=Decimal("10"),
        limit_price=Decimal("227.50"),
    )
)
commission = preflight.estimated_commission or 0
print(f"Estimated commission: ${commission:.2f}")
print(f"Order value: ${preflight.order_value:.2f}")
```

### Strategy Preflight Helpers (Async)

All four spread helpers are available on the async client with identical parameters — just `await` them.

```python
from decimal import Decimal
from public_api_sdk import OptionType

result = await client.strategy_preflight.credit_spread(
    symbol="AAPL",
    option_type=OptionType.CALL,
    expiration_date="2025-12-19",
    sell_strike=Decimal("195"),
    buy_strike=Decimal("200"),
    quantity=1,
    limit_price=Decimal("1.50"),
)
cost = float(result.estimated_cost)
print(f"Estimated credit: ${abs(cost):.2f}")
```

### Error Handling (Async)

```python
from public_api_sdk import AsyncPublicApiClient
from public_api_sdk.exceptions import (
    APIError,
    AuthenticationError,
    NotFoundError,
    RateLimitError,
    ServerError,
    ValidationError,
)

async with AsyncPublicApiClient(auth_config=..., config=...) as client:
    try:
        order = await client.place_order(order_request)
        filled = await order.wait_for_fill(timeout=60)
    except ValueError as e:
        # Local validation failed before any network call (e.g. bad strike order)
        print(f"Invalid parameters: {e}")
    except AuthenticationError:
        print("Invalid or expired credentials — regenerate your API key")
    except ValidationError as e:
        # HTTP 400 — invalid symbol, bad strike, insufficient buying power, etc.
        print(f"Request rejected: {e.message}")
        print(f"Details: {e.response_data}")
    except NotFoundError:
        # HTTP 404 — order not indexed yet (async placement) or unknown resource
        print("Resource not found — if this is an order, retry after a moment")
    except RateLimitError as e:
        wait = e.retry_after or 5
        print(f"Rate limited — retry after {wait}s")
    except ServerError:
        print("API server error — retry later")
    except APIError as e:
        # Catch-all for any other API error
        print(f"Unexpected API error ({e.status_code}): {e.message}")
```

The context manager ensures cleanup even when an exception propagates out of the `async with` block.

## Examples

### Complete Trading Workflow

See `example.py` for a complete trading workflow example that demonstrates:
- Getting accounts
- Retrieving quotes
- Performing preflight calculations
- Placing orders
- Checking order status
- Cancel and replace an open order
- Getting portfolio information
- Retrieving account history

### Strategy Preflight Example

See `example_strategy_preflight.py` for a self-contained example that:
- Fetches a live quote to anchor strikes to the current market price
- Resolves the nearest option expiration automatically
- Runs all four spread types (CALL/PUT × credit/debit) back-to-back

`example_async_strategy_preflight.py` is the async equivalent, running the same four spreads through the OSI-direct preflight helpers on `AsyncPublicApiClient`.

### Historic Bar Data Example

See `example_historic_data.py` for a runnable example that demonstrates:
- Fetching a full year of daily bars
- Intraday bars with an aggregation override (5-minute, 30-minute)
- Performance-since-purchase using `BarPeriod.SINCE_PURCHASE`
- Fetching multiple symbols concurrently with the async client

### Options Trading Example

See `example_options.py` for a comprehensive options trading example that shows:
- Getting option expirations
- Retrieving option chains
- Getting option Greeks
- Performing multi-leg preflight calculations
- Placing multi-leg option orders

### Order Status Subscriptions

See `example_order_subscription.py` for three ways to track an order after placement:
- Callback-based status updates via `new_order.subscribe_updates()`
- Synchronous waiting with `wait_for_status()` / `wait_for_fill()`
- Async callbacks on order updates

### Order & Trade Stream

See `example_account_stream.py` for the WebSocket stream, sync and async:
- Callbacks for order updates and trades, with REST state loaded on every (re)connect
- The async iterator with `StreamConnectedEvent` / `StreamDisconnectedEvent`
- Read-only: it places no orders

```bash
$ python examples/example_account_stream.py                      # sync callbacks, runs for 2 minutes
$ STREAM_MODE=async python examples/example_account_stream.py    # async iterator
$ STREAM_SECONDS=900 python examples/example_account_stream.py   # run longer
```

Place or cancel an order in the Public app while it runs to see events arrive.

### Price Subscription (Sync)

See `example_price_subscription.py` for complete examples including:
- Basic subscription usage
- Advanced async callbacks
- Multiple concurrent subscriptions
- Custom price alert system

### Price-Triggered Order Bot

See `example_price_triggered_order.py` for a small bot that combines price subscriptions with order placement:
- Monitors a symbol via `client.price_stream` until a target price is reached
- Places a limit order when the threshold triggers, then tracks it via `NewOrder`
- Ships with a `DRY_RUN` guard (defaults to on) so it's safe to run as-is

### Async Client

See `example_async_client.py` for a full async example that demonstrates:
- API-key authentication with the async context manager
- Concurrent account + portfolio fetch with `asyncio.gather`
- One-off quote snapshot before subscribing
- Cancel and replace an open order (commented-out template; crypto/options only)
- Two independent async price subscriptions (one per symbol, 1-second polling)
- Async callbacks with bid-ask spread and percentage-change tracking
- Mid-run pause and resume of an individual subscription
- Dynamic polling-frequency adjustment without re-subscribing
- Subscription-info inspection at runtime
- End-of-run summary stats

## Error Handling

All API errors inherit from `APIError` and carry a `status_code`, `response_data`, and — when the API provides one — a machine-readable `error_code` for full context.

| Exception | HTTP status | Typical cause |
|-----------|-------------|---------------|
| `AuthenticationError` | 401 | Expired or revoked API key / token |
| `ValidationError` | 400 | Invalid symbol, bad strike, wrong price sign, insufficient buying power |
| `NotFoundError` | 404 | Order not yet indexed after async placement, unknown resource |
| `RateLimitError` | 429 | Too many requests — check `retry_after` for backoff duration |
| `ServerError` | 5xx | Transient server error — retry after a short wait |
| `StreamError` | any or none | An order & trade stream stopped for good, e.g. `max_reconnect_attempts` exhausted |
| `StreamHandshakeError` | 400, 401, 403, 429, 5xx | The stream's WebSocket handshake was rejected; `retryable` is `True` for 429 and 5xx |
| `APIError` | any | Base class; catches all of the above |

```python
from decimal import Decimal
from public_api_sdk import OptionType
from public_api_sdk.exceptions import (
    APIError,
    AuthenticationError,
    NotFoundError,
    RateLimitError,
    ServerError,
    ValidationError,
)

try:
    result = client.strategy_preflight.credit_spread(
        symbol="AAPL",
        option_type=OptionType.CALL,
        expiration_date="2025-12-19",
        sell_strike=Decimal("195"),
        buy_strike=Decimal("200"),
        quantity=1,
        limit_price=Decimal("1.50"),
    )
except ValueError as e:
    # Local validation failed before any network call
    # e.g. strikes in the wrong order, non-positive limit_price
    print(f"Invalid parameters: {e}")
except AuthenticationError:
    print("Invalid or expired credentials — regenerate your API key")
except ValidationError as e:
    # HTTP 400 from the API — bad symbol, unsupported expiration, etc.
    print(f"Request rejected: {e.message}")
    print(f"Details: {e.response_data}")
except NotFoundError:
    print("Resource not found")
except RateLimitError as e:
    import time
    wait = e.retry_after or 5
    print(f"Rate limited — waiting {wait}s")
    time.sleep(wait)
    # retry ...
except ServerError:
    print("Server error — retry after a moment")
except APIError as e:
    print(f"Unexpected API error ({e.status_code}): {e.message}")
finally:
    client.close()
```

Stream errors are not raised by `client.stream()` itself, which returns right away. They reach you through `on_error`, `stream.wait()` and `stream.error` on the sync stream, and are raised from `async for` on the async stream. The stream handles routine closes, `429` and `5xx` on its own by reconnecting; see [Order & Trade Stream](#order--trade-stream-websocket).

```python
from public_api_sdk import StreamError, StreamHandshakeError

stream = client.stream(on_order=on_order, max_reconnect_attempts=10)
try:
    stream.wait()
except StreamHandshakeError as e:
    print(f"Handshake rejected ({e.status_code}): {e.message}")   # 400 or 403: fix the arguments
except StreamError as e:
    print(f"Stream stopped: {e.message}")
```

## Important Notes

- Order placement is asynchronous on the exchange side. Always use `get_order()` or `wait_for_fill()` to confirm the final status.
- For accounts with a default account number configured, the `account_id` parameter is optional in most methods.
- Both clients manage token acquisition and refresh automatically — no manual token handling is needed.
- **Sync client:** always call `client.close()` when done to clean up resources. It also closes open order & trade streams.
- **Async client:** prefer `async with AsyncPublicApiClient(...) as client:` — this cancels all subscriptions, closes open streams and closes the HTTP connection automatically. If you manage the lifecycle manually, call `await client.close()`.
- **Order & trade stream:** delivery is at-most-once with no replay, so reload state from the REST API on every connect. An account allows 5 open connections; close streams you no longer need.
