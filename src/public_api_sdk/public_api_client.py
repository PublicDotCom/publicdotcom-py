import time
import warnings
import weakref
from datetime import datetime
from decimal import Decimal
from typing import List, Optional, Union

from .account_stream import (
    AccountStream,
    ConnectCallback,
    DisconnectCallback,
    ErrorCallback,
    OrderCallback,
    TradeCallback,
)
from .api_client import ApiClient
from .auth_config import AuthConfig
from .auth_manager import AuthManager
from .auth_provider import ApiKeyAuthProvider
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
    NewOrder,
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
from .models.new_order import WaitTimeoutError
from .order_subscription_manager import OrderSubscriptionManager
from .price_stream import PriceStream
from .short_order import (
    FlattenAndShortResult,
    _build_flatten_long_order_request,
    _build_short_order_request,
    _build_short_preflight_request,
    _get_equity_position_quantity,
)
from .strategy_preflight import (
    StrategyPreflight,
    _SpreadKind,
    _build_two_leg_spread_order_request,
    _build_two_leg_spread_request,
)
from .stream_common import (
    DEFAULT_PING_INTERVAL,
    AccountsArg,
    ChannelsArg,
    normalize_accounts,
    normalize_channels,
)
from .subscription_manager import PriceSubscriptionManager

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


class PublicApiClientConfiguration:
    DEFAULT: "PublicApiClientConfiguration"

    def __init__(
        self,
        default_account_number: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        # explicit base_url overrides the default production URL
        self.base_url = base_url or PROD_BASE_URL
        self.default_account_number = default_account_number

    def get_base_url(self) -> str:
        return self.base_url


PublicApiClientConfiguration.DEFAULT = PublicApiClientConfiguration()


class PublicApiClient:
    """Public API client"""

    def __init__(
        self,
        auth_config: AuthConfig,
        config: PublicApiClientConfiguration = PublicApiClientConfiguration.DEFAULT,
    ) -> None:
        """Initialize the trading client.

        Args:
            auth_config: Authentication configuration
            config: Configuration for the API client
        """
        super().__init__()

        self.config = config

        self.api_client = ApiClient(base_url=config.get_base_url())

        self.auth_manager = AuthManager(
            auth_provider=auth_config.create_provider(self.api_client)
        )

        # initialize subscription manager and price stream
        self._subscription_manager = PriceSubscriptionManager(
            get_quotes_func=self.get_quotes
        )
        self.price_stream = PriceStream(self._subscription_manager)

        # initialize order subscription manager
        self._order_subscription_manager = OrderSubscriptionManager(
            get_order_func=self.get_order
        )

        self.strategy_preflight = StrategyPreflight(
            preflight_func=self.perform_multi_leg_preflight_calculation
        )

        # account streams opened by stream(), closed by close()
        self._streams: "weakref.WeakSet[AccountStream]" = weakref.WeakSet()

    @property
    def api_endpoint(self) -> str:
        """The current API endpoint (base URL).

        This returns the underlying ApiClient's base URL. Assigning to this
        property will change the base URL used for subsequent requests, which
        is useful for directing a client to a different environment without
        recreating the client.
        """
        return self.api_client.base_url

    @api_endpoint.setter
    def api_endpoint(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError("api_endpoint must be a string URL")
        # normalize and set on the ApiClient so subsequent requests use it
        self.api_client.base_url = value.rstrip("/")

    def close(self) -> None:
        # stop subscription managers first
        if hasattr(self, "_subscription_manager"):
            self._subscription_manager.stop()
        if hasattr(self, "_order_subscription_manager"):
            self._order_subscription_manager.stop()
        for stream in list(getattr(self, "_streams", ())):
            stream.close()
        self.api_client.close()

    def stream(
        self,
        accounts: AccountsArg = None,
        channels: ChannelsArg = None,
        *,
        on_order: Optional[OrderCallback] = None,
        on_trade: Optional[TradeCallback] = None,
        on_connect: Optional[ConnectCallback] = None,
        on_disconnect: Optional[DisconnectCallback] = None,
        on_error: Optional[ErrorCallback] = None,
        ping_interval: float = DEFAULT_PING_INTERVAL,
        max_reconnect_attempts: Optional[int] = None,
        deduplicate: bool = True,
        start: bool = True,
    ) -> AccountStream:
        """Stream the order and trade events of accounts over a WebSocket.

        The stream runs on a background thread and calls the callbacks from
        it. It keeps the connection alive with a heartbeat and reconnects with
        backoff whenever the connection closes. It authenticates with the same
        access token as the REST calls.

        Delivery is at-most-once and nothing is replayed after a reconnect, so
        use ``on_connect`` to load the current state from the REST API. It is
        called on the first connect and after every reconnect, before any event
        of that connection is delivered.

        Args:
            accounts: An account number, a list of them, or ``"*"`` for all of
                the user's accounts at the moment of connecting. Defaults to
                the configured default account, or ``"*"`` without one.
            channels: ``StreamChannel.ORDER`` and/or ``StreamChannel.TRADE``
                (or their names). Defaults to both.
            on_order: Called with an :class:`OrderUpdateEvent` every time an
                order changes. ``event.order`` is the complete order.
            on_trade: Called with a :class:`TradeEvent` for every execution,
                and again with status ``CANCELLED`` if it is taken back.
            on_connect: Called with a :class:`StreamConnectedEvent` on every
                connect; ``is_reconnect`` tells the first one apart.
            on_disconnect: Called with a :class:`StreamDisconnectedEvent` when
                a connection ends or an attempt fails.
            on_error: Called with the :class:`StreamError` that stops the
                stream for good (also available as ``stream.error``).
            ping_interval: Seconds between heartbeats (default 60).
            max_reconnect_attempts: Consecutive failed attempts before giving
                up. ``None`` (the default) retries forever.
            deduplicate: Drop order events whose version is not newer than
                one already delivered, and repeated trade events.
            start: Connect right away. With False, call ``stream.start()``.

        Returns:
            The :class:`AccountStream`. Call ``close()`` when done, or use it
            as a context manager; ``client.close()`` closes it too.
        """
        account_stream = AccountStream(
            base_url=self.api_client.base_url,
            account_ids=normalize_accounts(
                accounts, self.config.default_account_number
            ),
            channels=normalize_channels(channels),
            token_provider=self._stream_access_token,
            on_order=on_order,
            on_trade=on_trade,
            on_connect=on_connect,
            on_disconnect=on_disconnect,
            on_error=on_error,
            ping_interval=ping_interval,
            max_reconnect_attempts=max_reconnect_attempts,
            deduplicate=deduplicate,
        )
        self._streams.add(account_stream)
        if start:
            account_stream.start()
        return account_stream

    def _stream_access_token(self, force_refresh: bool) -> str:
        """The access token for a stream handshake (the REST token)."""
        provider = self.auth_manager.auth_provider
        if force_refresh and isinstance(provider, ApiKeyAuthProvider):
            # pylint: disable=protected-access
            provider._create_personal_access_token()
        return provider.get_access_token()

    def __get_account_id(self, account_id: Optional[str] = None) -> str:
        if account_id:
            return account_id
        if self.config.default_account_number:
            return self.config.default_account_number
        raise ValueError("No account ID provided")

    def get_accounts(self) -> AccountsResponse:
        """Get accounts.

        Returns:
            Account list
        """
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get("/userapigateway/trading/account")
        return AccountsResponse(**response)

    def get_portfolio(self, account_id: Optional[str] = None) -> Portfolio:
        """
        Retrieves a snapshot of a specified account’s portfolio, including
        positions, equity breakdown, buying power, and open orders.
        Only non-IRA accounts are supported.

        Args:
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            Portfolio data including positions and balances
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            f"/userapigateway/trading/{account_id}/portfolio/v2"
        )
        return Portfolio(**response)

    def get_unrealized_tax_lots(
        self, account_id: Optional[str] = None
    ) -> UnrealizedLotsSummaryResponse:
        """Retrieve an overview of unrealized tax lots for an account.

        Requires the ``trading.read`` scope.

        Args:
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            UnrealizedLotsSummaryResponse with per-symbol lot summaries and totals
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            f"/userapigateway/trading/{account_id}/taxlots/unrealized"
        )
        return UnrealizedLotsSummaryResponse(**response)

    def get_unrealized_tax_lots_for_symbol(
        self,
        symbol: str,
        account_id: Optional[str] = None,
        price: Optional[str] = None,
    ) -> UnrealizedLotsDetailResponse:
        """Retrieve detailed unrealized tax lots for a specific symbol.

        Requires the ``trading.read`` scope.

        Args:
            symbol: The ticker to retrieve lots for.
            account_id: Account ID (optional if `default_account_number` is set)
            price: Optional explicit price used to calculate gain/loss. When
                supplied, the current price and gain/loss reflect this value.

        Returns:
            UnrealizedLotsDetailResponse with the individual lots for the symbol
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        params = {"price": price} if price is not None else None
        response = self.api_client.get(
            f"/userapigateway/trading/{account_id}/taxlots/unrealized/{symbol}",
            params=params,
        )
        return UnrealizedLotsDetailResponse(**response)

    def get_unrealized_tax_lots_csv(
        self, account_id: Optional[str] = None
    ) -> Base64File:
        """Retrieve unrealized tax lots for an account as a base64-encoded CSV.

        Requires the ``trading.read`` scope.

        Args:
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            Base64File whose ``base64_data`` holds the base64-encoded CSV export
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            f"/userapigateway/trading/{account_id}/taxlots/csv/unrealized"
        )
        return Base64File(**response)

    def get_history(
        self,
        history_request: Optional[HistoryRequest] = None,
        account_id: Optional[str] = None,
    ) -> HistoryResponsePage:
        """
        Retrieve account history.

        Fetches a paginated list of historical account events — including
        trades, money movements, and position adjustments — for the specified
        account. Supports optional time-range filtering (start/end) and
        pagination via the nextToken continuation token.
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            f"/userapigateway/trading/{account_id}/history",
            params=(
                history_request.model_dump(by_alias=True, exclude_none=True)
                if history_request
                else None
            ),
        )
        return HistoryResponsePage(**response)

    def get_all_instruments(
        self,
        instruments_request: Optional[InstrumentsRequest] = None,
        account_id: Optional[str] = None,
    ) -> InstrumentsResponse:
        """
        Retrieve all trading instruments.

        This method returns a comprehensive list of instruments available for trading,
        with support for filtering by security type and various trading capabilities.
        All filter parameters are optional and can be combined to narrow down results.
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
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

    def get_instrument(
        self, symbol: str, instrument_type: InstrumentType
    ) -> Instrument:
        """
        Retrieve a single instrument.

        Retrieves detailed reference data for a single trading instrument,
        identified by its symbol and security type. Use this when you already
        know the symbol and type.
        """
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            f"/userapigateway/trading/instruments/{symbol}/{instrument_type.value}"
        )
        return Instrument(**response)

    def search_bonds(
        self,
        bond_search_request: Optional[BondSearchRequest] = None,
    ) -> BondSearchResponsePage:
        """
        Filtered search for fixed income instruments.

        Returns a paged list of fixed income instruments from the bonds hub
        with support for filtering, sorting, and pagination. All filters are
        optional; see `BondSearchRequest` for the available criteria.
        """
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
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

    def get_bond_details(
        self, symbol: str, account_id: Optional[str] = None
    ) -> BondDetailsResponse:
        """
        Retrieve bond details.

        Returns comprehensive bond instrument details including pricing,
        ratings, and maturity information. Requires the `marketdata` scope.
        Available to individual investors.

        Args:
            symbol: Bond symbol (typically CUSIP-BOND format)
            account_id: Account ID (optional if `default_account_number` is set)
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            f"/userapigateway/marketdata/{account_id}/bond-details/{symbol}"
        )
        return BondDetailsResponse(**response)

    def get_quotes(
        self, instruments: List[OrderInstrument], account_id: Optional[str] = None
    ) -> List[Quote]:
        """Get real-time market quotes for a set of instruments.

        Supported instrument types: EQUITY, OPTION, CRYPTO, and INDEX.

        Args:
            instruments: List of instruments to quote
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            List of quotes
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        request = QuoteRequest(instruments=instruments)
        response = self.api_client.post(
            f"/userapigateway/marketdata/{account_id}/quotes",
            json_data=request.model_dump(by_alias=True, exclude_none=True),
        )
        quotes = response.get("quotes", [])
        return [Quote(**quote) for quote in quotes]

    def get_option_expirations(
        self,
        expirations_request: OptionExpirationsRequest,
        account_id: Optional[str] = None,
    ) -> OptionExpirationsResponse:
        """
        Retrieve option expiration dates.

        Returns available option expiration dates for a given instrument.
        Requires the `marketdata` scope. Supported types: EQUITY,
        UNDERLYING_SECURITY_FOR_INDEX_OPTION.
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.post(
            f"/userapigateway/marketdata/{account_id}/option-expirations",
            json_data=expirations_request.model_dump(by_alias=True, exclude_none=True),
        )
        return OptionExpirationsResponse(**response)

    def get_option_chain(
        self,
        option_chain_request: OptionChainRequest,
        account_id: Optional[str] = None,
    ) -> OptionChainResponse:
        """
        Retrieve option chain.

        Returns the option chain for a given instrument. Requires the `marketdata`
        scope. Supported types: EQUITY, UNDERLYING_SECURITY_FOR_INDEX_OPTION.
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.post(
            f"/userapigateway/marketdata/{account_id}/option-chain",
            json_data=option_chain_request.model_dump(by_alias=True, exclude_none=True),
        )
        return OptionChainResponse(**response)

    def get_bars(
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
        self.auth_manager.refresh_token_if_needed()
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
        response = self.api_client.get(path, params=params or None)
        return BarsResponse(**response)

    def get_event_contract_bars(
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
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            f"/userapigateway/historicdata/event-contracts/{event_id}"
            f"/bars/{period.value}",
            params={"symbols": ",".join(symbols)},
        )
        return EventContractChartsResponse(**response)

    def get_event_categories(self) -> EventCategoriesResponse:
        """List the categories for browsing event contracts.

        Each category carries its subcategories and the frequency filters it
        supports. Pass a returned ``category`` value to ``get_event_summary``.

        Returns:
            EventCategoriesResponse with the available categories.
        """
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            "/userapigateway/eventcontract/summary/categories"
        )
        return EventCategoriesResponse(**response)

    def get_event_summary(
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
        self.auth_manager.refresh_token_if_needed()
        request = event_summary_request or EventSummaryRequest()
        response = self.api_client.post(
            "/userapigateway/eventcontract/summary",
            json_data=request.model_dump(by_alias=True, exclude_none=True),
        )
        return EventSummaryPage(**response)

    def get_event_details(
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
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            f"/userapigateway/eventcontract/details/{event_symbol.strip()}",
            params={"includeAllOutcomes": "true" if include_all_outcomes else "false"},
        )
        return EventDetails(**response)

    def get_current_event(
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
            page = self.get_event_summary(request)
            events.extend(page.content)
            if not page.next_token:
                break
            request.next_token = page.next_token
        return _pick_current_event(events, series, _utcnow())

    def wait_for_current_event(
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
            event = self.get_current_event(
                series, frequency, category=category, subcategory=subcategory
            )
            if event is not None:
                return event
            if deadline is not None and time.monotonic() >= deadline:
                raise WaitTimeoutError(f"No open {series} event within {timeout}s")
            delay = poll_interval
            if deadline is not None:
                delay = min(delay, max(deadline - time.monotonic(), 0))
            time.sleep(delay)

    def wait_for_settlement(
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
                self.get_event_details(event_symbol), outcome_id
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
            time.sleep(delay)

    def get_option_greeks(
        self,
        osi_symbols: List[str],
        account_id: Optional[str] = None,
    ) -> GreeksResponse:
        """
        Get option greeks for multiple option contracts specified in OSI
        (Options Symbology Initiative) normalized format. Maximum 250
        contracts per request.

        Args:
            osi_symbols: List of OSI-normalized option symbols
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            GreeksResponse containing greeks for each requested symbol
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            f"/userapigateway/option-details/{account_id}/greeks",
            params={"osiSymbols": osi_symbols}
        )
        return GreeksResponse(**response)

    def get_option_greek(
        self,
        osi_symbol: str,
        account_id: Optional[str] = None,
    ) -> OptionGreeksResponse:
        """
        Get option greeks for a single option symbol (OSI-normalized format)

        Args:
            osi_symbol: OSI-normalized option symbol
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            OptionGreeks for the requested symbol
        """
        greeks_response = self.get_option_greeks(
            osi_symbols=[osi_symbol],
            account_id=account_id
        )
        if not greeks_response.greeks:
            raise ValueError(f"No greeks found for symbol: {osi_symbol}")
        return greeks_response.greeks[0]

    def get_strategy_quote(
        self,
        request: StrategyQuoteRequest,
        account_id: Optional[str] = None,
    ) -> StrategyQuoteDto:
        """Get a quote for a multi-leg option strategy.

        Returns combined pricing for the strategy along with a signed quote for
        each leg.

        Args:
            request: StrategyQuoteRequest describing the base symbol and legs.
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            StrategyQuoteDto with the strategy price, bid/ask, and per-leg quotes
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.post(
            f"/userapigateway/option-details/{account_id}/strategy-details/quote",
            json_data=request.model_dump(by_alias=True, exclude_none=True),
        )
        return StrategyQuoteDto(**response)

    def perform_preflight_calculation(
        self,
        preflight_request: PreflightRequest,
        account_id: Optional[str] = None,
    ) -> PreflightResponse:
        """
        Calculates the estimated financial impact of a potential trade before execution.

        Performs preflight calculations for a single-leg order (a transaction
        involving a single security) to provide comprehensive cost estimates
        and account impact details. Returns estimated
        commission, regulatory fees, order value, buying power requirements,
        margin impact, and other trade-specific information to help users make
        informed trading decisions before order placement. Note that these are
        estimates only, and actual execution values may vary depending on
        market conditions.

        This may be called before submitting an actual order to understand the
        potential financial implications.

        Args:
            preflight_request: PreflightRequest
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            Response contains estimated costs, fees, and other information
            needed before placing a single-leg order.
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.post(
            f"/userapigateway/trading/{account_id}/preflight/single-leg",
            json_data=preflight_request.model_dump(by_alias=True, exclude_none=True),
        )
        return PreflightResponse(**response)

    def preflight_short_order(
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
        """Preflight a quantity-based equity short-sale order.

        The API represents short-sale intent as ``SELL`` plus
        ``openCloseIndicator=OPEN``. This helper always sends that intent and
        does not expose notional ``amount`` orders.
        """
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
        return self.perform_preflight_calculation(request, account_id)

    def perform_multi_leg_preflight_calculation(
        self,
        preflight_request: PreflightMultiLegRequest,
        account_id: Optional[str] = None,
    ) -> PreflightMultiLegResponse:
        """
        Calculates the estimated financial impact of a complex multi-leg trade
        before execution.

        Performs preflight calculations for a multi-leg order (a transaction
        involving multiple securities or options strategies such as spreads,
        straddles, or combinations) to provide comprehensive cost estimates
        and account impact details. Returns estimated commission, regulatory
        fees, total order value, buying power requirements, margin impact,
        net credit/debit amounts, and strategy-specific information to help users
        make informed trading decisions before order placement.

        This handles complex options strategies and calculates the combined
        effect of all legs in the trade. Note that these are estimates only,
        and actual execution values may vary depending on market conditions and
        fill prices.

        This may be called before submitting an actual multi-leg order to understand
        the potential financial implications of the strategy.

        Args:
            preflight_request: PreflightRequest
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            Response contains estimated costs, fees, and other information
            needed before placing a single-leg order.
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.post(
            f"/userapigateway/trading/{account_id}/preflight/multi-leg",
            json_data=preflight_request.model_dump(by_alias=True, exclude_none=True),
        )
        return PreflightMultiLegResponse(**response)

    def preflight_call_credit_spread(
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
        """Preflight a Bear Call Spread (CALL credit spread).

        Sells a lower-strike call and buys a higher-strike call as protection.
        Profits if the underlying stays *below* the sell strike at expiry. Net
        cash flow at entry is a credit.

        Args:
            sell_contract_osi: OSI symbol of the lower-strike CALL to sell
                (e.g. ``"AAPL251219C00190000"``).
            buy_contract_osi: OSI symbol of the higher-strike CALL to buy.
            quantity: Number of spread contracts.
            limit_price: Minimum net credit to accept, as a positive value
                (e.g. ``Decimal("2.50")`` for a $2.50 per-share credit). The
                SDK negates this for the API automatically.
            time_in_force: ``DAY`` (default) or ``GTD``.
            expiration_time: Required when ``time_in_force`` is ``GTD``.
            validate_order: If ``False``, runs a hypothetical "what-if"
                preflight that doesn't check the order against current account
                state. Server defaults to ``True``.
            equity_market_session: Market session to evaluate the order in
                (``CORE``, ``EXTENDED`` or ``TWENTY_FOUR_HOURS``). Omitted
                when ``None``; the server defaults to ``CORE``.
            account_id: Account ID (optional when ``default_account_number``
                is set on the client).

        Returns:
            ``PreflightMultiLegResponse`` with estimated credit, commission,
            and buying-power impact.

        Raises:
            ValueError: If either OSI fails to parse, the legs don't share an
                underlying or expiration, either leg is not a CALL, or
                ``sell_strike >= buy_strike``.
            ValidationError: If the API rejects the request (HTTP 400).
            APIError: For any other API error.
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
        return self.perform_multi_leg_preflight_calculation(request, account_id)

    def preflight_call_debit_spread(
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
        """Preflight a Bull Call Spread (CALL debit spread).

        Buys a lower-strike call and sells a higher-strike call to offset
        the cost. Profits if the underlying rises *above* the sell strike
        at expiry. Net cash flow at entry is a debit.

        Args:
            sell_contract_osi: OSI symbol of the higher-strike CALL to sell.
            buy_contract_osi: OSI symbol of the lower-strike CALL to buy.
            quantity: Number of spread contracts.
            limit_price: Maximum net debit to pay, as a positive value
                (e.g. ``Decimal("3.00")`` for a $3.00 per-share debit).
            time_in_force: ``DAY`` (default) or ``GTD``.
            expiration_time: Required when ``time_in_force`` is ``GTD``.
            validate_order: If ``False``, skips account-state validation.
            equity_market_session: Market session (``CORE``, ``EXTENDED`` or
                ``TWENTY_FOUR_HOURS``). Omitted when ``None``.
            account_id: Account ID (optional when ``default_account_number``
                is set on the client).

        Returns:
            ``PreflightMultiLegResponse`` with estimated cost and impact.

        Raises:
            ValueError: If either OSI fails to parse, the legs don't share an
                underlying or expiration, either leg is not a CALL, or
                ``buy_strike >= sell_strike``.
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
        return self.perform_multi_leg_preflight_calculation(request, account_id)

    def preflight_put_credit_spread(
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
        """Preflight a Bull Put Spread (PUT credit spread).

        Sells a higher-strike put and buys a lower-strike put as protection.
        Profits if the underlying stays *above* the sell strike at expiry.
        Net cash flow at entry is a credit.

        Args:
            sell_contract_osi: OSI symbol of the higher-strike PUT to sell.
            buy_contract_osi: OSI symbol of the lower-strike PUT to buy.
            quantity: Number of spread contracts.
            limit_price: Minimum net credit to accept, as a positive value.
                The SDK negates this for the API automatically.
            time_in_force: ``DAY`` (default) or ``GTD``.
            expiration_time: Required when ``time_in_force`` is ``GTD``.
            validate_order: If ``False``, skips account-state validation.
            equity_market_session: Market session (``CORE``, ``EXTENDED`` or
                ``TWENTY_FOUR_HOURS``). Omitted when ``None``.
            account_id: Account ID (optional when ``default_account_number``
                is set on the client).

        Raises:
            ValueError: If either OSI fails to parse, the legs don't share an
                underlying or expiration, either leg is not a PUT, or
                ``sell_strike <= buy_strike``.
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
        return self.perform_multi_leg_preflight_calculation(request, account_id)

    def preflight_put_debit_spread(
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
        """Preflight a Bear Put Spread (PUT debit spread).

        Buys a higher-strike put and sells a lower-strike put to offset
        the cost. Profits if the underlying falls *below* the sell strike
        at expiry. Net cash flow at entry is a debit.

        Args:
            sell_contract_osi: OSI symbol of the lower-strike PUT to sell.
            buy_contract_osi: OSI symbol of the higher-strike PUT to buy.
            quantity: Number of spread contracts.
            limit_price: Maximum net debit to pay, as a positive value.
            time_in_force: ``DAY`` (default) or ``GTD``.
            expiration_time: Required when ``time_in_force`` is ``GTD``.
            validate_order: If ``False``, skips account-state validation.
            equity_market_session: Market session (``CORE``, ``EXTENDED`` or
                ``TWENTY_FOUR_HOURS``). Omitted when ``None``.
            account_id: Account ID (optional when ``default_account_number``
                is set on the client).

        Raises:
            ValueError: If either OSI fails to parse, the legs don't share an
                underlying or expiration, either leg is not a PUT, or
                ``buy_strike <= sell_strike``.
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
        return self.perform_multi_leg_preflight_calculation(request, account_id)

    def place_call_credit_spread(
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
    ) -> NewOrder:
        """Place a Bear Call Spread (CALL credit spread).

        This submits a live multi-leg order. Pass ``order_id`` to control the
        idempotency key; otherwise the SDK generates a UUIDv4 automatically.
        ``limit_price`` is the minimum credit to accept as a positive value.
        """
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
        return self.place_multileg_order(request, account_id)

    def place_call_debit_spread(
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
    ) -> NewOrder:
        """Place a Bull Call Spread (CALL debit spread).

        This submits a live multi-leg order. ``limit_price`` is the maximum
        debit to pay as a positive value.
        """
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
        return self.place_multileg_order(request, account_id)

    def place_put_credit_spread(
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
    ) -> NewOrder:
        """Place a Bull Put Spread (PUT credit spread).

        This submits a live multi-leg order. ``limit_price`` is the minimum
        credit to accept as a positive value.
        """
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
        return self.place_multileg_order(request, account_id)

    def place_put_debit_spread(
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
    ) -> NewOrder:
        """Place a Bear Put Spread (PUT debit spread).

        This submits a live multi-leg order. ``limit_price`` is the maximum
        debit to pay as a positive value.
        """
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
        return self.place_multileg_order(request, account_id)

    def place_short_order(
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
    ) -> NewOrder:
        """Place a quantity-based equity short-sale order.

        The API represents short-sale intent as ``SELL`` plus
        ``openCloseIndicator=OPEN``. This helper always sends that intent and
        does not expose notional ``amount`` orders. Pass ``order_id`` to
        control the idempotency key; otherwise the SDK generates a UUIDv4.
        """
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
        return self.place_order(request, account_id)

    def preflight_buy_event_contract(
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
        return self.perform_preflight_calculation(request, account_id)

    def buy_event_contract(
        self,
        contract: Union[EventContract, str],
        quantity: Union[Decimal, int] = 1,
        *,
        limit_price: Optional[Union[Decimal, float, str]] = None,
        order_id: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> NewOrder:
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
            NewOrder for tracking the order (``wait_for_fill``, ``cancel``, ...).

        Raises:
            ValueError: If no price can be determined, ``limit_price`` is not
                in whole cents or not between 0.01 and 0.99, or ``quantity``
                is not positive.
        """
        request = _build_event_contract_buy_order(
            contract, quantity, limit_price, order_id
        )
        return self.place_order(request, account_id)

    def flatten_and_go_short(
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
    ) -> FlattenAndShortResult:
        """Flatten an existing long equity position, then place a short order.

        Experimental: use with caution. This is a two-order workflow, not an
        atomic exchange operation, and market conditions may change between
        the flatten fill and the short entry.

        If the account is long ``symbol``, this places a market SELL/CLOSE
        order for the long quantity, waits for it to fill, re-fetches the
        portfolio to confirm no long position remains, and only then places
        the short-sale order via :meth:`place_short_order`.

        If the account is already flat or short, no flatten order is placed and
        the short order is submitted immediately.
        """
        account_id = self.__get_account_id(account_id)
        normalized_symbol = symbol.strip().upper()

        portfolio = self.get_portfolio(account_id=account_id)
        initial_quantity = _get_equity_position_quantity(
            portfolio, normalized_symbol
        )

        flatten_order: Optional[NewOrder] = None
        flatten_filled_order: Optional[Order] = None

        if initial_quantity > 0:
            flatten_request = _build_flatten_long_order_request(
                symbol=normalized_symbol,
                quantity=initial_quantity,
                equity_market_session=equity_market_session,
                order_id=flatten_order_id,
            )
            flatten_order = self.place_order(flatten_request, account_id=account_id)
            flatten_filled_order = flatten_order.wait_for_fill(
                timeout=flatten_timeout,
                polling_interval=polling_interval,
            )

            refreshed_portfolio = self.get_portfolio(account_id=account_id)
            remaining_quantity = _get_equity_position_quantity(
                refreshed_portfolio, normalized_symbol
            )
            if remaining_quantity > 0:
                raise RuntimeError(
                    f"Long position in {normalized_symbol} remains after flatten "
                    f"order {flatten_order.order_id}: quantity={remaining_quantity}. "
                    "Short order was not placed."
                )

        short_order = self.place_short_order(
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

        return FlattenAndShortResult(
            initial_position_quantity=initial_quantity,
            flatten_order=flatten_order,
            flatten_filled_order=flatten_filled_order,
            short_order=short_order,
        )

    def place_order(
        self,
        order_request: OrderRequest,
        account_id: Optional[str] = None,
    ) -> NewOrder:
        """Place a single-leg order.

        Bracket orders: set `order_request.order_class` to `BRACKET`, `OCO` or
        `OTO` and supply `take_profit` and/or `stop_loss`. The returned
        `NewOrder` tracks the *entry* order; the exit legs are placed
        automatically when the entry fills, and every leg of the bracket
        carries the entry's order ID as its `bracket_id`.

        Args:
            order_request: OrderRequest
            account_id: Account ID

        Returns:
            NewOrder object for tracking and managing the order
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.post(
            f"/userapigateway/trading/{account_id}/order",
            json_data=order_request.model_dump(by_alias=True, exclude_none=True),
        )
        order_response = OrderResult(**response)

        return NewOrder(
            order_id=order_response.order_id,
            account_id=account_id,
            client=self,
            subscription_manager=self._order_subscription_manager,
        )

    def place_multileg_order(
        self,
        order_request: MultilegOrderRequest,
        account_id: Optional[str] = None,
    ) -> NewOrder:
        """Place a multi-leg order.

        Submits a new multi-leg order asynchronously for the specified account.
        Note: Order placement is asynchronous. This response confirms submission only.
        Use the returned NewOrder object to track status and updates.

        Args:
            order_request: MultilegOrderRequest
            account_id: Account ID

        Returns:
            NewOrder object for tracking and managing the order
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.post(
            f"/userapigateway/trading/{account_id}/order/multileg",
            json_data=order_request.model_dump(by_alias=True, exclude_none=True),
        )
        order_result = OrderResult(**response)

        return NewOrder(
            order_id=order_result.order_id,
            account_id=account_id,
            client=self,
            subscription_manager=self._order_subscription_manager,
        )

    def get_order(
        self,
        order_id: str,
        account_id: Optional[str] = None,
    ) -> OrderV2:
        """
        Retrieves the status and details of a specific order for the given account.

        Works only for orders created within the last 30 days; older orders
        return 404 (`NotFoundError`). The returned `OrderV2` is a subclass of
        `Order` that additionally reports the market session, the
        fill/replace/modification timestamps and the individual trades.

        Args:
            order_id: Order ID
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            OrderV2 details, including the status and trades.
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.get(
            f"/userapigateway/trading/{account_id}/order/{order_id}"
        )
        return OrderV2(**response)

    def get_order_v2(
        self,
        order_id: str,
        account_id: Optional[str] = None,
    ) -> OrderV2:
        """
        Deprecated alias of `get_order`.

        The dedicated v2 get-order endpoint was removed from the API;
        `get_order` now returns the same `OrderV2` view. This method delegates
        to `get_order` and will be removed in a future release.

        Args:
            order_id: Order ID
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            OrderV2 details, including the status and trades.
        """
        warnings.warn(
            "get_order_v2() is deprecated; use get_order(), which now returns OrderV2",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.get_order(order_id, account_id=account_id)

    def search_orders(
        self,
        order_search_request: Optional[OrderSearchRequest] = None,
        account_id: Optional[str] = None,
    ) -> List[OrderV2]:
        """
        Search order details and status for orders matching the given criteria.

        Returns at most 500 orders, and only orders created within the last
        30 days. All filters are optional — pass no request (or an empty
        `OrderSearchRequest`) to list every order in the window.

        Args:
            order_search_request: Optional filters — status, creation time
                range, instruments, side, open/close indicator, security type.
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            List of matching OrderV2 records (each including its trades).
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        request = order_search_request or OrderSearchRequest()
        response = self.api_client.post(
            f"/userapigateway/trading/{account_id}/order/search",
            json_data=request.model_dump(by_alias=True, exclude_none=True),
        )
        return [OrderV2(**order) for order in response.get("orders", [])]

    def cancel_order(
        self,
        order_id: str,
        account_id: Optional[str] = None,
    ) -> None:
        """
        Submits an asynchronous request to cancel the specified order.\n\n
        Note: While most cancellations are processed immediately during market
        hours, this is not guaranteed.\nAlways use the `get_order` method to
        confirm whether the order has been cancelled.

        Args:
            order_id: Order ID to cancel
            account_id: Account ID (optional if `default_account_number` is set)
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        self.api_client.delete(f"/userapigateway/trading/{account_id}/order/{order_id}")

    def cancel_and_replace_order(
        self,
        request: CancelAndReplaceRequest,
        account_id: Optional[str] = None,
    ) -> NewOrder:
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
            account_id: Account ID (optional if `default_account_number` is set)

        Returns:
            NewOrder object for tracking the replacement order
        """
        account_id = self.__get_account_id(account_id)
        self.auth_manager.refresh_token_if_needed()
        response = self.api_client.put(
            f"/userapigateway/trading/{account_id}/order",
            json_data=request.model_dump(by_alias=True, exclude_none=True),
        )
        order_response = OrderResult(**response)
        return NewOrder(
            order_id=order_response.order_id,
            account_id=account_id,
            client=self,
            subscription_manager=self._order_subscription_manager,
        )
