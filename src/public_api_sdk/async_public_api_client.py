"""AsyncPublicApiClient — async counterpart to PublicApiClient."""

import asyncio
import time
import warnings
import weakref
from datetime import datetime
from decimal import Decimal
from typing import List, Optional, TYPE_CHECKING, Union

import httpx

from .async_account_stream import AsyncAccountStream
from .async_api_client import AsyncApiClient
from .async_auth_provider import AsyncApiKeyAuthProvider, AsyncAuthManager
from .async_order_subscription_manager import AsyncOrderSubscriptionManager
from .async_price_stream import AsyncPriceStream
from .async_strategy_preflight import AsyncStrategyPreflight
from .async_subscription_manager import AsyncPriceSubscriptionManager
from .stream_common import (
    DEFAULT_PING_INTERVAL,
    AccountsArg,
    ChannelsArg,
    normalize_accounts,
    normalize_channels,
)
from .strategy_preflight import (
    _SpreadKind,
    _build_two_leg_spread_order_request,
    _build_two_leg_spread_request,
)
from .models import (
    AccountsResponse,
    BarAggregation,
    BarPeriod,
    BarsResponse,
    Base64File,
    BondDetailsResponse,
    BondSearchRequest,
    BondSearchResponsePage,
    CancelAndReplaceRequest,
    EquityMarketSession,
    EventContractBarPeriod,
    EventContractChartsResponse,
    EventCategoriesResponse,
    EventContract,
    EventDetails,
    EventFrequency,
    EventOutcome,
    EventSummary,
    EventSummaryPage,
    EventSummaryRequest,
    GreeksResponse,
    HistoryRequest,
    HistoryResponsePage,
    Instrument,
    InstrumentsRequest,
    InstrumentsResponse,
    InstrumentType,
    MultilegOrderRequest,
    OptionChainRequest,
    OptionChainResponse,
    OptionExpirationsRequest,
    OptionExpirationsResponse,
    OptionGreeksResponse,
    Order,
    OrderInstrument,
    OrderRequest,
    OrderResult,
    OrderSearchRequest,
    OrderType,
    OrderV2,
    Portfolio,
    PreflightMultiLegRequest,
    PreflightMultiLegResponse,
    PreflightRequest,
    PreflightResponse,
    Quote,
    QuoteRequest,
    StrategyQuoteDto,
    StrategyQuoteRequest,
    TimeInForce,
    TradingSessionToggle,
    UnrealizedLotsDetailResponse,
    UnrealizedLotsSummaryResponse,
)
from .models.async_new_order import AsyncNewOrder
from .models.new_order import WaitTimeoutError
from .event_contract_helpers import (
    DEFAULT_EVENT_POLL_INTERVAL,
    DEFAULT_SETTLEMENT_POLL_INTERVAL,
    _build_current_event_request,
    _build_event_contract_buy_order,
    _build_event_contract_buy_preflight,
    _is_settled,
    _normalize_series,
    _pick_current_event,
    _settlement_outcome,
    _utcnow,
)
from .short_order import (
    AsyncFlattenAndShortResult,
    _build_flatten_long_order_request,
    _build_short_order_request,
    _build_short_preflight_request,
    _get_equity_position_quantity,
)

if TYPE_CHECKING:
    from .auth_config import AsyncAuthConfig

PROD_BASE_URL = "https://api.public.com"

_BAR_INSTRUMENT_TYPES = frozenset(
    {
        InstrumentType.EQUITY,
        InstrumentType.CRYPTO,
        InstrumentType.OPTION,
        InstrumentType.INDEX,
        InstrumentType.EVENTCONTRACT,
    }
)

_MAX_EVENT_CONTRACT_SYMBOLS = 8


class AsyncPublicApiClientConfiguration:
    """Configuration for AsyncPublicApiClient."""

    DEFAULT: "AsyncPublicApiClientConfiguration"

    def __init__(
        self,
        default_account_number: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> None:
        self.base_url = base_url or PROD_BASE_URL
        self.default_account_number = default_account_number

    def get_base_url(self) -> str:
        return self.base_url


AsyncPublicApiClientConfiguration.DEFAULT = AsyncPublicApiClientConfiguration()


class AsyncPublicApiClient:
    """Async Public.com trading API client.

    All API methods are coroutines and must be awaited.  Supports the async
    context manager protocol so resources are cleaned up automatically::

        async with AsyncPublicApiClient(auth_config) as client:
            accounts = await client.get_accounts()
            quotes   = await client.get_quotes([OrderInstrument(...)])

    Token acquisition is *lazy*: the first API call triggers a token fetch.
    No I/O is performed in ``__init__``.

    Args:
        auth_config: Authentication configuration (ApiKeyAuthConfig or OAuthAuthConfig)
        config: Optional client configuration (base URL, default account number)
        http_client: Optional pre-configured httpx.AsyncClient. When provided,
            the SDK uses it for all requests and will not close it on
            ``close()`` — the caller owns the lifecycle.
    """

    def __init__(
        self,
        auth_config: "AsyncAuthConfig",
        config: AsyncPublicApiClientConfiguration = AsyncPublicApiClientConfiguration.DEFAULT,
        *,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.config = config

        self.api_client = AsyncApiClient(
            base_url=config.get_base_url(), http_client=http_client
        )

        async_provider = auth_config.create_async_provider(self.api_client)
        self.auth_manager = AsyncAuthManager(auth_provider=async_provider)

        self._subscription_manager = AsyncPriceSubscriptionManager(
            get_quotes_func=self.get_quotes
        )
        self.price_stream = AsyncPriceStream(self._subscription_manager)

        self._order_subscription_manager = AsyncOrderSubscriptionManager(
            get_order_func=self.get_order
        )

        self.strategy_preflight = AsyncStrategyPreflight(
            preflight_func=self.perform_multi_leg_preflight_calculation
        )

        # account streams opened by stream(), closed by close()
        self._streams: "weakref.WeakSet[AsyncAccountStream]" = weakref.WeakSet()

    # ------------------------------------------------------------------ #
    # Context manager                                                      #
    # ------------------------------------------------------------------ #

    async def __aenter__(self) -> "AsyncPublicApiClient":
        return self

    async def __aexit__(
        self,
        exc_type: object,
        exc_val: object,
        exc_tb: object,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Cancel subscription tasks, close streams and the HTTP client."""
        await self._subscription_manager.stop()
        await self._order_subscription_manager.stop()
        for stream in list(getattr(self, "_streams", ())):
            await stream.close()
        await self.api_client.aclose()

    # ------------------------------------------------------------------ #
    # Account stream (WebSocket)                                           #
    # ------------------------------------------------------------------ #

    def stream(
        self,
        accounts: AccountsArg = None,
        channels: ChannelsArg = None,
        *,
        ping_interval: float = DEFAULT_PING_INTERVAL,
        max_reconnect_attempts: Optional[int] = None,
        deduplicate: bool = True,
    ) -> AsyncAccountStream:
        """Stream the order and trade events of accounts over a WebSocket.

        Returns an :class:`AsyncAccountStream` to iterate, preferably with
        ``async with``. The connection runs as a task in the current event
        loop, keeps itself alive with a heartbeat and reconnects with backoff
        whenever it closes. It authenticates with the same access token as
        the REST calls.

        The iterator yields :class:`OrderUpdateEvent` and :class:`TradeEvent`,
        plus a :class:`StreamConnectedEvent` on every connect and a
        :class:`StreamDisconnectedEvent` when a connection ends. Delivery is
        at-most-once and nothing is replayed after a reconnect: load the
        current state from the REST API on each ``StreamConnectedEvent``.

        Example::

            async with client.stream(channels=[StreamChannel.ORDER]) as stream:
                async for event in stream:
                    if isinstance(event, OrderUpdateEvent):
                        print(event.order.status)

        Args:
            accounts: An account number, a list of them, or ``"*"`` for all of
                the user's accounts at the moment of connecting. Defaults to
                the configured default account, or ``"*"`` without one.
            channels: ``StreamChannel.ORDER`` and/or ``StreamChannel.TRADE``
                (or their names). Defaults to both.
            ping_interval: Seconds between heartbeats (default 60).
            max_reconnect_attempts: Consecutive failed attempts before giving
                up with a :class:`StreamError`. ``None`` retries forever.
            deduplicate: Drop order events whose version is not newer than
                one already delivered, and repeated trade events.
        """
        account_stream = AsyncAccountStream(
            base_url=self.api_client.base_url,
            account_ids=normalize_accounts(
                accounts, self.config.default_account_number
            ),
            channels=normalize_channels(channels),
            token_provider=self._stream_access_token,
            ping_interval=ping_interval,
            max_reconnect_attempts=max_reconnect_attempts,
            deduplicate=deduplicate,
        )
        self._streams.add(account_stream)
        return account_stream

    async def _stream_access_token(self, force_refresh: bool) -> str:
        """The access token for a stream handshake (the REST token)."""
        provider = self.auth_manager.auth_provider
        if force_refresh and isinstance(provider, AsyncApiKeyAuthProvider):
            # pylint: disable=protected-access
            await provider._create_personal_access_token()
        return await provider.get_access_token()

    # ------------------------------------------------------------------ #
    # Endpoint property                                                    #
    # ------------------------------------------------------------------ #

    @property
    def api_endpoint(self) -> str:
        """The current API base URL.

        Assigning a new URL redirects all subsequent requests without
        recreating the client.
        """
        return self.api_client.base_url

    @api_endpoint.setter
    def api_endpoint(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError("api_endpoint must be a string URL")
        self.api_client.base_url = value.rstrip("/")

    # ------------------------------------------------------------------ #
    # Internal helpers                                                     #
    # ------------------------------------------------------------------ #

    def _get_account_id(self, account_id: Optional[str] = None) -> str:
        if account_id:
            return account_id
        if self.config.default_account_number:
            return self.config.default_account_number
        raise ValueError("No account ID provided")

    # ------------------------------------------------------------------ #
    # Account / portfolio                                                  #
    # ------------------------------------------------------------------ #

    async def get_accounts(self) -> AccountsResponse:
        """Get all accounts associated with the authenticated user.

        Returns:
            AccountsResponse containing account list
        """
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get("/userapigateway/trading/account")
        return AccountsResponse(**response)

    async def get_portfolio(self, account_id: Optional[str] = None) -> Portfolio:
        """Retrieve a snapshot of an account's portfolio.

        Args:
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            Portfolio including positions, balances, and buying power
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            f"/userapigateway/trading/{account_id}/portfolio/v2"
        )
        return Portfolio(**response)

    async def get_unrealized_tax_lots(
        self, account_id: Optional[str] = None
    ) -> UnrealizedLotsSummaryResponse:
        """Retrieve an overview of unrealized tax lots for an account. Async.

        Requires the ``trading.read`` scope.

        Args:
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            UnrealizedLotsSummaryResponse with per-symbol lot summaries and totals
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            f"/userapigateway/trading/{account_id}/taxlots/unrealized"
        )
        return UnrealizedLotsSummaryResponse(**response)

    async def get_unrealized_tax_lots_for_symbol(
        self,
        symbol: str,
        account_id: Optional[str] = None,
        price: Optional[str] = None,
    ) -> UnrealizedLotsDetailResponse:
        """Retrieve detailed unrealized tax lots for a specific symbol. Async.

        Requires the ``trading.read`` scope.

        Args:
            symbol: The ticker to retrieve lots for.
            account_id: Account ID (optional when default_account_number is set)
            price: Optional explicit price used to calculate gain/loss.

        Returns:
            UnrealizedLotsDetailResponse with the individual lots for the symbol
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        params = {"price": price} if price is not None else None
        response = await self.api_client.get(
            f"/userapigateway/trading/{account_id}/taxlots/unrealized/{symbol}",
            params=params,
        )
        return UnrealizedLotsDetailResponse(**response)

    async def get_unrealized_tax_lots_csv(
        self, account_id: Optional[str] = None
    ) -> Base64File:
        """Retrieve unrealized tax lots for an account as a base64 CSV. Async.

        Requires the ``trading.read`` scope.

        Args:
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            Base64File whose ``base64_data`` holds the base64-encoded CSV export
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            f"/userapigateway/trading/{account_id}/taxlots/csv/unrealized"
        )
        return Base64File(**response)

    async def get_history(
        self,
        history_request: Optional[HistoryRequest] = None,
        account_id: Optional[str] = None,
    ) -> HistoryResponsePage:
        """Retrieve paginated account history.

        Args:
            history_request: Optional time range and pagination parameters
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            HistoryResponsePage with events and optional continuation token
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            f"/userapigateway/trading/{account_id}/history",
            params=(
                history_request.model_dump(by_alias=True, exclude_none=True)
                if history_request
                else None
            ),
        )
        return HistoryResponsePage(**response)

    # ------------------------------------------------------------------ #
    # Instruments                                                          #
    # ------------------------------------------------------------------ #

    async def get_all_instruments(
        self,
        instruments_request: Optional[InstrumentsRequest] = None,
        account_id: Optional[str] = None,
    ) -> InstrumentsResponse:
        """Retrieve all available trading instruments.

        Args:
            instruments_request: Optional filters (type, capabilities)
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            InstrumentsResponse with the matching instruments
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            "/userapigateway/trading/instruments",
            params=(
                instruments_request.model_dump(
                    by_alias=True, exclude_none=True, mode="json"
                )
                if instruments_request
                else None
            ),
        )
        return InstrumentsResponse(**response)

    async def get_instrument(
        self, symbol: str, instrument_type: InstrumentType
    ) -> Instrument:
        """Retrieve details for a specific instrument.

        Args:
            symbol: Ticker symbol
            instrument_type: Type of instrument (e.g. EQUITY, OPTION)

        Returns:
            Instrument details
        """
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            f"/userapigateway/trading/instruments/{symbol}/{instrument_type.value}"
        )
        return Instrument(**response)

    async def search_bonds(
        self,
        bond_search_request: Optional[BondSearchRequest] = None,
    ) -> BondSearchResponsePage:
        """Filtered search for fixed income instruments.

        Returns a paged list of fixed income instruments from the bonds hub
        with support for filtering, sorting, and pagination.

        Args:
            bond_search_request: Optional filters, sorting, and pagination
                (see `BondSearchRequest`)

        Returns:
            BondSearchResponsePage with the matching bond instruments
        """
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            "/userapigateway/trading/instruments/bonds",
            params=(
                bond_search_request.model_dump(
                    by_alias=True, exclude_none=True, mode="json"
                )
                if bond_search_request
                else None
            ),
        )
        return BondSearchResponsePage(**response)

    async def get_bond_details(
        self, symbol: str, account_id: Optional[str] = None
    ) -> BondDetailsResponse:
        """Retrieve bond details.

        Returns comprehensive bond instrument details including pricing,
        ratings, and maturity information. Requires the `marketdata` scope.

        Args:
            symbol: Bond symbol (typically CUSIP-BOND format)
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            BondDetailsResponse for the requested bond
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            f"/userapigateway/marketdata/{account_id}/bond-details/{symbol}"
        )
        return BondDetailsResponse(**response)

    # ------------------------------------------------------------------ #
    # Market data                                                          #
    # ------------------------------------------------------------------ #

    async def get_quotes(
        self,
        instruments: List[OrderInstrument],
        account_id: Optional[str] = None,
    ) -> List[Quote]:
        """Get quotes for one or more instruments.

        Args:
            instruments: List of instruments to quote
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            List of Quote objects
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        request = QuoteRequest(instruments=instruments)
        response = await self.api_client.post(
            f"/userapigateway/marketdata/{account_id}/quotes",
            json_data=request.model_dump(by_alias=True, exclude_none=True),
        )
        return [Quote(**q) for q in response.get("quotes", [])]

    async def get_option_expirations(
        self,
        expirations_request: OptionExpirationsRequest,
        account_id: Optional[str] = None,
    ) -> OptionExpirationsResponse:
        """Retrieve available option expiration dates for an instrument.

        Args:
            expirations_request: Instrument and type parameters
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            OptionExpirationsResponse with available expiration dates
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.post(
            f"/userapigateway/marketdata/{account_id}/option-expirations",
            json_data=expirations_request.model_dump(by_alias=True, exclude_none=True),
        )
        return OptionExpirationsResponse(**response)

    async def get_option_chain(
        self,
        option_chain_request: OptionChainRequest,
        account_id: Optional[str] = None,
    ) -> OptionChainResponse:
        """Retrieve the full option chain for an instrument.

        Args:
            option_chain_request: Instrument, expiration, and filter parameters
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            OptionChainResponse with calls and puts
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.post(
            f"/userapigateway/marketdata/{account_id}/option-chain",
            json_data=option_chain_request.model_dump(
                by_alias=True, exclude_none=True
            ),
        )
        return OptionChainResponse(**response)

    async def get_bars(
        self,
        symbol: str,
        period: BarPeriod,
        *,
        instrument_type: InstrumentType = InstrumentType.EQUITY,
        aggregation: Optional[BarAggregation] = None,
        purchase_date: Optional[str] = None,
        trading_session_toggle: Optional[TradingSessionToggle] = None,
        ipo_date: Optional[str] = None,
    ) -> BarsResponse:
        """Fetch OHLCV bar data for a symbol over a given time period.

        Args:
            symbol: The ticker symbol (e.g. ``"AAPL"``).
            period: The time window to retrieve (e.g. ``BarPeriod.YEAR``).
            instrument_type: One of ``EQUITY``, ``CRYPTO``, ``OPTION``, ``INDEX``,
                ``EVENTCONTRACT``. Defaults to ``EQUITY``. For several contracts
                of one event, prefer ``get_event_contract_bars``.
            aggregation: Optional bar size override. When omitted the server
                chooses an appropriate aggregation for the period.
            purchase_date: Required when ``period`` is ``BarPeriod.SINCE_PURCHASE``.
                Format: ``"YYYY-MM-DD"``.
            trading_session_toggle: Which sessions to include on the DAY equity
                chart. When omitted the server defaults to
                ``REGULAR_AND_EXTENDED_HOURS``. ``ALL_SESSIONS`` adds the
                overnight ATS sessions (``pre_market_overnight`` and
                ``post_market_overnight`` on the response).
            ipo_date: Optional. The asset's IPO / first-trade date. Format:
                ``"YYYY-MM-DD"``. When the asset is younger than the requested
                period, the server fetches a finer aggregation over the
                available post-IPO history (so the chart isn't a straight
                diagonal) and returns a ``leading_fill`` object on the response
                describing the flat lead-in for the pre-IPO portion. When
                omitted, behavior is unchanged. A future or unparseable value
                is ignored server-side. Not applied to the DAY chart.

        Returns:
            BarsResponse with pre-market, regular-market, and after-hours bars.
        """
        if instrument_type not in _BAR_INSTRUMENT_TYPES:
            raise ValueError(
                f"{instrument_type} is not supported for historic bars; "
                f"expected one of EQUITY, CRYPTO, OPTION, INDEX, EVENTCONTRACT"
            )
        await self.auth_manager.refresh_token_if_needed()
        path = (
            f"/userapigateway/historicdata/{instrument_type.value}"
            f"/{symbol}/{period.value}"
        )
        if aggregation is not None:
            path += f"/{aggregation.value}"
        params = {}
        if purchase_date:
            params["purchaseDate"] = purchase_date
        if trading_session_toggle is not None:
            params["tradingSessionToggle"] = trading_session_toggle.value
        if ipo_date:
            params["ipoDate"] = ipo_date
        response = await self.api_client.get(path, params=params or None)
        return BarsResponse(**response)

    async def get_event_contract_bars(
        self,
        event_id: str,
        period: EventContractBarPeriod,
        symbols: List[str],
    ) -> EventContractChartsResponse:
        """Fetch chart bars for up to 8 event contracts of one event.

        Prices and OHLC values are in dollars (0.00 to 1.00) for the side the
        symbol names, so a ``.N`` symbol carries the NO prices. The price is the
        implied probability — multiply by 100 for cents / percent. Bars start
        at the first period with a price, so charts in one response can start
        at different timestamps: align them by timestamp, not by index. A
        symbol is omitted from the response when it is unknown, has no candles,
        or has no price in the requested period.

        Args:
            event_id: The ``-EVENT`` grouping id the contracts belong to (e.g.
                ``"KALSHI.KXBALANCESHEET-EO26-EVENT"``). Used server-side to
                fetch current prices and, once the event has stopped trading,
                its close time.
            period: ``DAY``, ``WEEK``, ``MONTH`` or ``ALL``. Measured back from
                now, or from the event's close time once it has stopped trading.
            symbols: 1–8 ``-EVENTCONTRACT`` symbols (e.g.
                ``"KALSHI.KXBALANCESHEET-EO26-6.6.Y-EVENTCONTRACT"``). A single
                string is treated as one symbol.

        Returns:
            EventContractChartsResponse with one chart per symbol that has data.

        Raises:
            ValueError: If ``event_id`` is empty, or ``symbols`` is empty or
                holds more than 8 symbols.
        """
        if not event_id:
            raise ValueError("event_id is required")
        if isinstance(symbols, str):
            symbols = [symbols]
        symbols = [symbol.strip() for symbol in symbols if symbol and symbol.strip()]
        if not symbols:
            raise ValueError("At least one event contract symbol is required")
        if len(symbols) > _MAX_EVENT_CONTRACT_SYMBOLS:
            raise ValueError(
                f"At most {_MAX_EVENT_CONTRACT_SYMBOLS} event contract symbols "
                f"are allowed per request, got {len(symbols)}"
            )
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            f"/userapigateway/historicdata/event-contracts/{event_id}"
            f"/bars/{period.value}",
            params={"symbols": ",".join(symbols)},
        )
        return EventContractChartsResponse(**response)

    async def get_event_categories(self) -> EventCategoriesResponse:
        """List the categories for browsing event contracts.

        Each category carries its subcategories and the frequency filters it
        supports. Pass a returned ``category`` value to ``get_event_summary``.

        Returns:
            EventCategoriesResponse with the available categories.
        """
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            "/userapigateway/eventcontract/summary/categories"
        )
        return EventCategoriesResponse(**response)

    async def get_event_summary(
        self,
        event_summary_request: Optional[EventSummaryRequest] = None,
    ) -> EventSummaryPage:
        """Page through event summaries (prediction-market events).

        Optionally limited to a category and filtered by event symbol or
        frequency. Each result includes the event's symbol, title, volume and
        status; pass its ``event_symbol`` to ``get_event_details`` for outcomes,
        contracts and pricing. Results can include resolved and halted events.

        Up to 100 events are returned per page. To fetch the next page, send
        the same request with ``next_token`` set to the previous page's
        ``next_token``; it is ``None`` on the last page.

        Args:
            event_summary_request: Sorting, filters and pagination token.
                Defaults to ``EventSummaryRequest()`` (sorted by ``VOLUME``).

        Returns:
            EventSummaryPage with the events and the next page's token.

        Raises:
            ValidationError: If the API rejects the request body (HTTP 400).
        """
        await self.auth_manager.refresh_token_if_needed()
        request = event_summary_request or EventSummaryRequest()
        response = await self.api_client.post(
            "/userapigateway/eventcontract/summary",
            json_data=request.model_dump(by_alias=True, exclude_none=True),
        )
        return EventSummaryPage(**response)

    async def get_event_details(
        self,
        event_symbol: str,
        include_all_outcomes: bool = True,
    ) -> EventDetails:
        """Retrieve full details for a single event.

        Returns its outcomes, the YES/NO contracts for each outcome with current
        pricing, the trading timeline, and the CFTC contract terms.

        Args:
            event_symbol: The ``event_symbol`` returned by ``get_event_summary``
                (e.g. ``"KALSHI.KXBALANCESHEET-EO26"``).
            include_all_outcomes: When ``True`` (default) every outcome is
                returned; when ``False`` only a short list of up to 8 outcomes.
                ``outcome_count`` always reports the unfiltered total.

        Returns:
            EventDetails for the event.

        Raises:
            ValueError: If ``event_symbol`` is empty.
            ValidationError: If no event matches ``event_symbol`` (HTTP 400,
                error code ``7004``).
        """
        if not event_symbol or not event_symbol.strip():
            raise ValueError("event_symbol is required")
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            f"/userapigateway/eventcontract/details/{event_symbol.strip()}",
            params={"includeAllOutcomes": "true" if include_all_outcomes else "false"},
        )
        return EventDetails(**response)

    async def get_current_event(
        self,
        series: str,
        frequency: EventFrequency = EventFrequency.FIFTEEN_MINUTES,
        *,
        category: Optional[str] = None,
        subcategory: Optional[str] = None,
    ) -> Optional[EventSummary]:
        """Find the open event of a recurring series that closes soonest.

        For a 15-minute series such as ``"KXBTC15M"`` this is the window
        trading right now. Pages through the open events of ``frequency``
        (optionally within ``category``/``subcategory``) and keeps those whose
        ``series`` matches. Events whose resolution time has passed are
        skipped: the API keeps listing a window as unresolved for a few
        minutes after it closes.

        Args:
            series: Series ticker, e.g. ``"KXBTC15M"`` (see ``EventSummary.series``).
            frequency: How often the series recurs. Defaults to
                ``FIFTEEN_MINUTES``; pass e.g. ``ONE_HOUR`` for hourly series.
            category: Optional category to search, e.g. ``"Crypto"``.
            subcategory: Optional subcategory to search, e.g. ``"BTC"``.

        Returns:
            The current event, or ``None`` if the series has no open event
            (e.g. the next window is not listed yet).

        Raises:
            ValueError: If ``series`` is empty.
        """
        series = _normalize_series(series)
        request = _build_current_event_request(frequency, category, subcategory)
        events: List[EventSummary] = []
        while True:
            page = await self.get_event_summary(request)
            events.extend(page.content)
            if not page.next_token:
                break
            request.next_token = page.next_token
        return _pick_current_event(events, series, _utcnow())

    async def wait_for_current_event(
        self,
        series: str,
        frequency: EventFrequency = EventFrequency.FIFTEEN_MINUTES,
        *,
        category: Optional[str] = None,
        subcategory: Optional[str] = None,
        timeout: Optional[float] = None,
        poll_interval: float = DEFAULT_EVENT_POLL_INTERVAL,
    ) -> EventSummary:
        """Like ``get_current_event``, but wait until the series has an open event.

        Useful between windows: the next 15-minute window is typically listed
        a minute or two after the previous one closes.

        Args:
            series, frequency, category, subcategory: As for ``get_current_event``.
            timeout: Maximum seconds to wait (``None`` waits indefinitely).
            poll_interval: Seconds between checks (default 30).

        Returns:
            The current event.

        Raises:
            ValueError: If ``series`` is empty.
            WaitTimeoutError: If no event is open within ``timeout``.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            event = await self.get_current_event(
                series, frequency, category=category, subcategory=subcategory
            )
            if event is not None:
                return event
            if deadline is not None and time.monotonic() >= deadline:
                raise WaitTimeoutError(f"No open {series} event within {timeout}s")
            delay = poll_interval
            if deadline is not None:
                delay = min(delay, max(deadline - time.monotonic(), 0))
            await asyncio.sleep(delay)

    async def wait_for_settlement(
        self,
        event_symbol: str,
        outcome_id: Optional[str] = None,
        *,
        timeout: Optional[float] = None,
        poll_interval: float = DEFAULT_SETTLEMENT_POLL_INTERVAL,
    ) -> EventOutcome:
        """Wait until an outcome of an event has settled.

        A 15-minute window settles a few minutes after it closes. Check the
        result with ``outcome.winner`` or ``outcome.won(contract)``.

        Args:
            event_symbol: The event, e.g. ``"KALSHI.KXBTC15M-26OCT201200"``.
            outcome_id: The outcome to watch. May be omitted for an event with
                a single outcome (such as a 15-minute "Up or Down" window).
            timeout: Maximum seconds to wait (``None`` waits indefinitely).
            poll_interval: Seconds between checks (default 20).

        Returns:
            The settled outcome; ``settled_outcome`` says how it settled.

        Raises:
            ValueError: If ``outcome_id`` is omitted for a multi-outcome event,
                or does not match an outcome of the event.
            WaitTimeoutError: If the outcome has not settled within ``timeout``.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            outcome = _settlement_outcome(
                await self.get_event_details(event_symbol), outcome_id
            )
            if _is_settled(outcome):
                return outcome
            if deadline is not None and time.monotonic() >= deadline:
                raise WaitTimeoutError(
                    f"{outcome.outcome_id} of {event_symbol} did not settle "
                    f"within {timeout}s (state {outcome.state})"
                )
            delay = poll_interval
            if deadline is not None:
                delay = min(delay, max(deadline - time.monotonic(), 0))
            await asyncio.sleep(delay)

    async def get_option_greeks(
        self,
        osi_symbols: List[str],
        account_id: Optional[str] = None,
    ) -> GreeksResponse:
        """Get option greeks for multiple OSI-normalized symbols.

        Args:
            osi_symbols: List of OSI-normalized option symbols
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            GreeksResponse with greeks for each requested symbol
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            f"/userapigateway/option-details/{account_id}/greeks",
            params={"osiSymbols": osi_symbols},
        )
        return GreeksResponse(**response)

    async def get_option_greek(
        self,
        osi_symbol: str,
        account_id: Optional[str] = None,
    ) -> OptionGreeksResponse:
        """Get option greeks for a single OSI-normalized symbol.

        Args:
            osi_symbol: OSI-normalized option symbol
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            OptionGreeks for the requested symbol
        """
        greeks_response = await self.get_option_greeks(
            osi_symbols=[osi_symbol], account_id=account_id
        )
        if not greeks_response.greeks:
            raise ValueError(f"No greeks found for symbol: {osi_symbol}")
        return greeks_response.greeks[0]

    async def get_strategy_quote(
        self,
        request: StrategyQuoteRequest,
        account_id: Optional[str] = None,
    ) -> StrategyQuoteDto:
        """Get a quote for a multi-leg option strategy. Async.

        Args:
            request: StrategyQuoteRequest describing the base symbol and legs.
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            StrategyQuoteDto with the strategy price, bid/ask, and per-leg quotes
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.post(
            f"/userapigateway/option-details/{account_id}/strategy-details/quote",
            json_data=request.model_dump(by_alias=True, exclude_none=True),
        )
        return StrategyQuoteDto(**response)

    # ------------------------------------------------------------------ #
    # Preflight calculations                                               #
    # ------------------------------------------------------------------ #

    async def perform_preflight_calculation(
        self,
        preflight_request: PreflightRequest,
        account_id: Optional[str] = None,
    ) -> PreflightResponse:
        """Estimate the financial impact of a single-leg order before placing it.

        Args:
            preflight_request: Order parameters to estimate
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            PreflightResponse with estimated commission, fees, and buying power impact
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.post(
            f"/userapigateway/trading/{account_id}/preflight/single-leg",
            json_data=preflight_request.model_dump(by_alias=True, exclude_none=True),
        )
        return PreflightResponse(**response)

    async def preflight_short_order(
        self,
        symbol: str,
        quantity: Decimal,
        *,
        order_type: OrderType = OrderType.MARKET,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        limit_price: Optional[Decimal] = None,
        stop_price: Optional[Decimal] = None,
        equity_market_session: Optional[EquityMarketSession] = None,
        validate_order: Optional[bool] = None,
        account_id: Optional[str] = None,
    ) -> PreflightResponse:
        """Preflight a quantity-based equity short-sale order. Async."""
        request = _build_short_preflight_request(
            symbol=symbol,
            quantity=quantity,
            order_type=order_type,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            limit_price=limit_price,
            stop_price=stop_price,
            equity_market_session=equity_market_session,
            validate_order=validate_order,
        )
        return await self.perform_preflight_calculation(request, account_id)

    async def perform_multi_leg_preflight_calculation(
        self,
        preflight_request: PreflightMultiLegRequest,
        account_id: Optional[str] = None,
    ) -> PreflightMultiLegResponse:
        """Estimate the financial impact of a multi-leg order before placing it.

        Args:
            preflight_request: Multi-leg order parameters to estimate
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            PreflightMultiLegResponse with net credit/debit, commission, and fees
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.post(
            f"/userapigateway/trading/{account_id}/preflight/multi-leg",
            json_data=preflight_request.model_dump(by_alias=True, exclude_none=True),
        )
        return PreflightMultiLegResponse(**response)

    async def preflight_call_credit_spread(
        self,
        sell_contract_osi: str,
        buy_contract_osi: str,
        quantity: int,
        limit_price: Decimal,
        *,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        validate_order: Optional[bool] = None,
        equity_market_session: Optional[EquityMarketSession] = None,
        account_id: Optional[str] = None,
    ) -> PreflightMultiLegResponse:
        """Preflight a Bear Call Spread (CALL credit spread). Async.

        See :meth:`PublicApiClient.preflight_call_credit_spread` for full
        argument and behaviour documentation.
        """
        request = _build_two_leg_spread_request(
            sell_contract_osi=sell_contract_osi,
            buy_contract_osi=buy_contract_osi,
            kind=_SpreadKind.CALL_CREDIT,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            validate_order=validate_order,
            equity_market_session=equity_market_session,
        )
        return await self.perform_multi_leg_preflight_calculation(request, account_id)

    async def preflight_call_debit_spread(
        self,
        sell_contract_osi: str,
        buy_contract_osi: str,
        quantity: int,
        limit_price: Decimal,
        *,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        validate_order: Optional[bool] = None,
        equity_market_session: Optional[EquityMarketSession] = None,
        account_id: Optional[str] = None,
    ) -> PreflightMultiLegResponse:
        """Preflight a Bull Call Spread (CALL debit spread). Async.

        See :meth:`PublicApiClient.preflight_call_debit_spread` for full
        argument and behaviour documentation.
        """
        request = _build_two_leg_spread_request(
            sell_contract_osi=sell_contract_osi,
            buy_contract_osi=buy_contract_osi,
            kind=_SpreadKind.CALL_DEBIT,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            validate_order=validate_order,
            equity_market_session=equity_market_session,
        )
        return await self.perform_multi_leg_preflight_calculation(request, account_id)

    async def preflight_put_credit_spread(
        self,
        sell_contract_osi: str,
        buy_contract_osi: str,
        quantity: int,
        limit_price: Decimal,
        *,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        validate_order: Optional[bool] = None,
        equity_market_session: Optional[EquityMarketSession] = None,
        account_id: Optional[str] = None,
    ) -> PreflightMultiLegResponse:
        """Preflight a Bull Put Spread (PUT credit spread). Async.

        See :meth:`PublicApiClient.preflight_put_credit_spread` for full
        argument and behaviour documentation.
        """
        request = _build_two_leg_spread_request(
            sell_contract_osi=sell_contract_osi,
            buy_contract_osi=buy_contract_osi,
            kind=_SpreadKind.PUT_CREDIT,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            validate_order=validate_order,
            equity_market_session=equity_market_session,
        )
        return await self.perform_multi_leg_preflight_calculation(request, account_id)

    async def preflight_put_debit_spread(
        self,
        sell_contract_osi: str,
        buy_contract_osi: str,
        quantity: int,
        limit_price: Decimal,
        *,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        validate_order: Optional[bool] = None,
        equity_market_session: Optional[EquityMarketSession] = None,
        account_id: Optional[str] = None,
    ) -> PreflightMultiLegResponse:
        """Preflight a Bear Put Spread (PUT debit spread). Async.

        See :meth:`PublicApiClient.preflight_put_debit_spread` for full
        argument and behaviour documentation.
        """
        request = _build_two_leg_spread_request(
            sell_contract_osi=sell_contract_osi,
            buy_contract_osi=buy_contract_osi,
            kind=_SpreadKind.PUT_DEBIT,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            validate_order=validate_order,
            equity_market_session=equity_market_session,
        )
        return await self.perform_multi_leg_preflight_calculation(request, account_id)

    async def place_call_credit_spread(
        self,
        sell_contract_osi: str,
        buy_contract_osi: str,
        quantity: int,
        limit_price: Decimal,
        *,
        order_id: Optional[str] = None,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        account_id: Optional[str] = None,
    ) -> AsyncNewOrder:
        """Place a Bear Call Spread (CALL credit spread). Async."""
        request = _build_two_leg_spread_order_request(
            sell_contract_osi=sell_contract_osi,
            buy_contract_osi=buy_contract_osi,
            kind=_SpreadKind.CALL_CREDIT,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            order_id=order_id,
        )
        return await self.place_multileg_order(request, account_id)

    async def place_call_debit_spread(
        self,
        sell_contract_osi: str,
        buy_contract_osi: str,
        quantity: int,
        limit_price: Decimal,
        *,
        order_id: Optional[str] = None,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        account_id: Optional[str] = None,
    ) -> AsyncNewOrder:
        """Place a Bull Call Spread (CALL debit spread). Async."""
        request = _build_two_leg_spread_order_request(
            sell_contract_osi=sell_contract_osi,
            buy_contract_osi=buy_contract_osi,
            kind=_SpreadKind.CALL_DEBIT,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            order_id=order_id,
        )
        return await self.place_multileg_order(request, account_id)

    async def place_put_credit_spread(
        self,
        sell_contract_osi: str,
        buy_contract_osi: str,
        quantity: int,
        limit_price: Decimal,
        *,
        order_id: Optional[str] = None,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        account_id: Optional[str] = None,
    ) -> AsyncNewOrder:
        """Place a Bull Put Spread (PUT credit spread). Async."""
        request = _build_two_leg_spread_order_request(
            sell_contract_osi=sell_contract_osi,
            buy_contract_osi=buy_contract_osi,
            kind=_SpreadKind.PUT_CREDIT,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            order_id=order_id,
        )
        return await self.place_multileg_order(request, account_id)

    async def place_put_debit_spread(
        self,
        sell_contract_osi: str,
        buy_contract_osi: str,
        quantity: int,
        limit_price: Decimal,
        *,
        order_id: Optional[str] = None,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        account_id: Optional[str] = None,
    ) -> AsyncNewOrder:
        """Place a Bear Put Spread (PUT debit spread). Async."""
        request = _build_two_leg_spread_order_request(
            sell_contract_osi=sell_contract_osi,
            buy_contract_osi=buy_contract_osi,
            kind=_SpreadKind.PUT_DEBIT,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            order_id=order_id,
        )
        return await self.place_multileg_order(request, account_id)

    async def place_short_order(
        self,
        symbol: str,
        quantity: Decimal,
        *,
        order_id: Optional[str] = None,
        order_type: OrderType = OrderType.MARKET,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        limit_price: Optional[Decimal] = None,
        stop_price: Optional[Decimal] = None,
        equity_market_session: Optional[EquityMarketSession] = None,
        account_id: Optional[str] = None,
    ) -> AsyncNewOrder:
        """Place a quantity-based equity short-sale order. Async."""
        request = _build_short_order_request(
            symbol=symbol,
            quantity=quantity,
            order_type=order_type,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            limit_price=limit_price,
            stop_price=stop_price,
            equity_market_session=equity_market_session,
            order_id=order_id,
        )
        return await self.place_order(request, account_id)

    async def preflight_buy_event_contract(
        self,
        contract: Union[EventContract, str],
        quantity: Union[Decimal, int] = 1,
        *,
        limit_price: Optional[Union[Decimal, float, str]] = None,
        account_id: Optional[str] = None,
    ) -> PreflightResponse:
        """Price a buy of an event contract without placing it.

        Same arguments as ``buy_event_contract``. ``estimated_cost`` includes
        the commission and exchange fee.
        """
        request = _build_event_contract_buy_preflight(contract, quantity, limit_price)
        return await self.perform_preflight_calculation(request, account_id)

    async def buy_event_contract(
        self,
        contract: Union[EventContract, str],
        quantity: Union[Decimal, int] = 1,
        *,
        limit_price: Optional[Union[Decimal, float, str]] = None,
        order_id: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> AsyncNewOrder:
        """Buy an event contract (a YES or NO side) with a DAY limit order.

        Args:
            contract: The contract to buy, e.g. ``outcome.yes`` from
                ``get_event_details``, or its symbol
                (e.g. ``"KALSHI.KXBTC15M-26OCT201200-00.Y"``).
            quantity: Number of contracts (default 1).
            limit_price: Most to pay per contract, in whole dollars-and-cents
                between 0.01 and 0.99. Defaults to the contract's ask rounded
                up to a whole cent; required when ``contract`` is a symbol.
            order_id: Idempotency key; a UUIDv4 is generated when omitted.
            account_id: Account ID (optional if ``default_account_number`` is set).

        Returns:
            AsyncNewOrder for tracking the order (``wait_for_fill``, ``cancel``, ...).

        Raises:
            ValueError: If no price can be determined, ``limit_price`` is not
                in whole cents or not between 0.01 and 0.99, or ``quantity``
                is not positive.
        """
        request = _build_event_contract_buy_order(
            contract, quantity, limit_price, order_id
        )
        return await self.place_order(request, account_id)

    async def flatten_and_go_short(
        self,
        symbol: str,
        short_quantity: Decimal,
        *,
        order_id: Optional[str] = None,
        flatten_order_id: Optional[str] = None,
        order_type: OrderType = OrderType.MARKET,
        time_in_force: TimeInForce = TimeInForce.DAY,
        expiration_time: Optional[datetime] = None,
        limit_price: Optional[Decimal] = None,
        stop_price: Optional[Decimal] = None,
        equity_market_session: Optional[EquityMarketSession] = None,
        flatten_timeout: Optional[float] = 60.0,
        polling_interval: float = 1.0,
        account_id: Optional[str] = None,
    ) -> AsyncFlattenAndShortResult:
        """Flatten an existing long equity position, then place a short order.

        Experimental: use with caution. This is a two-order workflow, not an
        atomic exchange operation, and market conditions may change between
        the flatten fill and the short entry.
        """
        account_id = self._get_account_id(account_id)
        normalized_symbol = symbol.strip().upper()

        portfolio = await self.get_portfolio(account_id=account_id)
        initial_quantity = _get_equity_position_quantity(
            portfolio, normalized_symbol
        )

        flatten_order: Optional[AsyncNewOrder] = None
        flatten_filled_order: Optional[Order] = None

        if initial_quantity > 0:
            flatten_request = _build_flatten_long_order_request(
                symbol=normalized_symbol,
                quantity=initial_quantity,
                equity_market_session=equity_market_session,
                order_id=flatten_order_id,
            )
            flatten_order = await self.place_order(
                flatten_request, account_id=account_id
            )
            flatten_filled_order = await flatten_order.wait_for_fill(
                timeout=flatten_timeout,
                polling_interval=polling_interval,
            )

            refreshed_portfolio = await self.get_portfolio(account_id=account_id)
            remaining_quantity = _get_equity_position_quantity(
                refreshed_portfolio, normalized_symbol
            )
            if remaining_quantity > 0:
                raise RuntimeError(
                    f"Long position in {normalized_symbol} remains after flatten "
                    f"order {flatten_order.order_id}: quantity={remaining_quantity}. "
                    "Short order was not placed."
                )

        short_order = await self.place_short_order(
            symbol=normalized_symbol,
            quantity=short_quantity,
            order_id=order_id,
            order_type=order_type,
            time_in_force=time_in_force,
            expiration_time=expiration_time,
            limit_price=limit_price,
            stop_price=stop_price,
            equity_market_session=equity_market_session,
            account_id=account_id,
        )

        return AsyncFlattenAndShortResult(
            initial_position_quantity=initial_quantity,
            flatten_order=flatten_order,
            flatten_filled_order=flatten_filled_order,
            short_order=short_order,
        )

    # ------------------------------------------------------------------ #
    # Order placement                                                      #
    # ------------------------------------------------------------------ #

    async def place_order(
        self,
        order_request: OrderRequest,
        account_id: Optional[str] = None,
    ) -> AsyncNewOrder:
        """Place a single-leg order.

        Bracket orders: set `order_request.order_class` to `BRACKET`, `OCO` or
        `OTO` and supply `take_profit` and/or `stop_loss`. The returned
        `AsyncNewOrder` tracks the *entry* order; the exit legs are placed
        automatically when the entry fills, and every leg of the bracket
        carries the entry's order ID as its `bracket_id`.

        Args:
            order_request: Order parameters
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            AsyncNewOrder for tracking the order status
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.post(
            f"/userapigateway/trading/{account_id}/order",
            json_data=order_request.model_dump(by_alias=True, exclude_none=True),
        )
        order_response = OrderResult(**response)
        return AsyncNewOrder(
            order_id=order_response.order_id,
            account_id=account_id,
            client=self,
            subscription_manager=self._order_subscription_manager,
        )

    async def place_multileg_order(
        self,
        order_request: MultilegOrderRequest,
        account_id: Optional[str] = None,
    ) -> AsyncNewOrder:
        """Place a multi-leg order.

        Args:
            order_request: Multi-leg order parameters
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            AsyncNewOrder for tracking the order status
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.post(
            f"/userapigateway/trading/{account_id}/order/multileg",
            json_data=order_request.model_dump(by_alias=True, exclude_none=True),
        )
        order_result = OrderResult(**response)
        return AsyncNewOrder(
            order_id=order_result.order_id,
            account_id=account_id,
            client=self,
            subscription_manager=self._order_subscription_manager,
        )

    # ------------------------------------------------------------------ #
    # Order retrieval / cancellation                                       #
    # ------------------------------------------------------------------ #

    async def get_order(
        self,
        order_id: str,
        account_id: Optional[str] = None,
    ) -> OrderV2:
        """Retrieve the status and details of a specific order.

        Works only for orders created within the last 30 days; older orders
        return 404 (`NotFoundError`). The returned `OrderV2` is a subclass of
        `Order` that additionally reports the market session, the
        fill/replace/modification timestamps and the individual trades.

        Args:
            order_id: The order ID to retrieve
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            OrderV2 with current status, fill details and trades
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.get(
            f"/userapigateway/trading/{account_id}/order/{order_id}"
        )
        return OrderV2(**response)

    async def get_order_v2(
        self,
        order_id: str,
        account_id: Optional[str] = None,
    ) -> OrderV2:
        """Deprecated alias of `get_order`.

        The dedicated v2 get-order endpoint was removed from the API;
        `get_order` now returns the same `OrderV2` view. This method delegates
        to `get_order` and will be removed in a future release.

        Args:
            order_id: The order ID to retrieve
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            OrderV2 with current status, fill details and trades
        """
        warnings.warn(
            "get_order_v2() is deprecated; use get_order(), which now returns OrderV2",
            DeprecationWarning,
            stacklevel=2,
        )
        return await self.get_order(order_id, account_id=account_id)

    async def search_orders(
        self,
        order_search_request: Optional[OrderSearchRequest] = None,
        account_id: Optional[str] = None,
    ) -> List[OrderV2]:
        """Search orders matching the given criteria.

        Returns at most 500 orders, and only orders created within the last
        30 days. All filters are optional — pass no request (or an empty
        `OrderSearchRequest`) to list every order in the window.

        Args:
            order_search_request: Optional filters — status, creation time
                range, instruments, side, open/close indicator, security type.
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            List of matching OrderV2 records (each including its trades)
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        request = order_search_request or OrderSearchRequest()
        response = await self.api_client.post(
            f"/userapigateway/trading/{account_id}/order/search",
            json_data=request.model_dump(by_alias=True, exclude_none=True),
        )
        return [OrderV2(**order) for order in response.get("orders", [])]

    async def cancel_order(
        self,
        order_id: str,
        account_id: Optional[str] = None,
    ) -> None:
        """Submit an asynchronous cancellation request for an order.

        Note: Use get_order() or subscribe_updates() to confirm cancellation.

        Args:
            order_id: The order ID to cancel
            account_id: Account ID (optional when default_account_number is set)
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        await self.api_client.delete(
            f"/userapigateway/trading/{account_id}/order/{order_id}"
        )

    async def cancel_and_replace_order(
        self,
        request: CancelAndReplaceRequest,
        account_id: Optional[str] = None,
    ) -> AsyncNewOrder:
        """Cancel an existing order and replace it with a new one atomically.

        A replacement lets you modify an open order (for example, its quantity
        or price) without cancelling and resubmitting it manually. Replacement
        is asynchronous — the response confirms submission only; use
        `get_order` to verify the order status or execution details after
        replacement. Supported for equity, option, and crypto quantity orders.

        Bracket orders: the opening (entry) order cannot be replaced. The
        closing legs — take-profit, stop-loss, and both legs of an OCO — accept
        `limit_price` and `stop_price` replacements only; `quantity`,
        `order_type` and `expiration` must be resubmitted unchanged.

        Args:
            request: CancelAndReplaceRequest with the existing order ID, a unique
                request ID, and the new order parameters.
            account_id: Account ID (optional when default_account_number is set)

        Returns:
            AsyncNewOrder for tracking the replacement order
        """
        account_id = self._get_account_id(account_id)
        await self.auth_manager.refresh_token_if_needed()
        response = await self.api_client.put(
            f"/userapigateway/trading/{account_id}/order",
            json_data=request.model_dump(by_alias=True, exclude_none=True),
        )
        order_response = OrderResult(**response)
        return AsyncNewOrder(
            order_id=order_response.order_id,
            account_id=account_id,
            client=self,
            subscription_manager=self._order_subscription_manager,
        )
