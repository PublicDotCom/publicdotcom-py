"""equityMarketSession on multi-leg preflight requests.

The multi-leg preflight endpoint accepts ``equityMarketSession`` (CORE,
EXTENDED, TWENTY_FOUR_HOURS), the same field single-leg requests already
carry. The SDK sends it only when set and leaves the decision about which
sessions a strategy may use to the API.

The multi-leg *placement* body (``ApiMultilegOrderRequest``) does not list the
field in the API spec, so ``MultilegOrderRequest`` does not get it.

Client tests patch ApiClient and AuthManager so no real HTTP calls are made.
"""

from decimal import Decimal
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from public_api_sdk import (
    ApiKeyAuthConfig,
    AsyncPublicApiClient,
    AsyncPublicApiClientConfiguration,
    PublicApiClient,
    PublicApiClientConfiguration,
)
from public_api_sdk.models.option import (
    LegInstrument,
    LegInstrumentType,
    MultilegOrderRequest,
    OrderLegRequest,
    PreflightMultiLegRequest,
)
from public_api_sdk.models.order import (
    EquityMarketSession,
    OpenCloseIndicator,
    OrderExpirationRequest,
    OrderSide,
    OrderType,
    TimeInForce,
)

_ACCOUNT = "ACC123"
_PREFLIGHT_PATH = f"/userapigateway/trading/{_ACCOUNT}/preflight/multi-leg"
_SELL = "AAPL251219C00190000"
_BUY = "AAPL251219C00195000"

_SPREAD_METHODS = (
    "preflight_call_credit_spread",
    "preflight_call_debit_spread",
    "preflight_put_credit_spread",
    "preflight_put_debit_spread",
)


def _legs() -> List[OrderLegRequest]:
    return [
        OrderLegRequest(
            instrument=LegInstrument(symbol=_SELL, type=LegInstrumentType.OPTION),
            side=OrderSide.SELL,
            open_close_indicator=OpenCloseIndicator.OPEN,
            ratio_quantity=1,
        ),
        OrderLegRequest(
            instrument=LegInstrument(symbol=_BUY, type=LegInstrumentType.OPTION),
            side=OrderSide.BUY,
            open_close_indicator=OpenCloseIndicator.OPEN,
            ratio_quantity=1,
        ),
    ]


def _covered_call_legs() -> List[OrderLegRequest]:
    return [
        OrderLegRequest(
            instrument=LegInstrument(symbol="AAPL", type=LegInstrumentType.EQUITY),
            side=OrderSide.BUY,
            ratio_quantity=100,
        ),
        OrderLegRequest(
            instrument=LegInstrument(symbol=_BUY, type=LegInstrumentType.OPTION),
            side=OrderSide.SELL,
            open_close_indicator=OpenCloseIndicator.OPEN,
            ratio_quantity=1,
        ),
    ]


def _preflight_request(**overrides: Any) -> PreflightMultiLegRequest:
    fields: Dict[str, Any] = {
        "order_type": OrderType.LIMIT,
        "expiration": OrderExpirationRequest(time_in_force=TimeInForce.DAY),
        "quantity": 1,
        "limit_price": Decimal("1.50"),
        "legs": _legs(),
    }
    fields.update(overrides)
    return PreflightMultiLegRequest(**fields)


def _wire(request: PreflightMultiLegRequest) -> Dict[str, Any]:
    """The JSON body the client sends for ``request``."""
    return request.model_dump(by_alias=True, exclude_none=True)


def _preflight_response() -> Dict[str, Any]:
    return {
        "baseSymbol": "AAPL",
        "orderValue": "150.00",
        "legs": [
            {
                "instrument": {"symbol": _SELL, "type": "OPTION"},
                "side": "SELL",
                "ratioQuantity": 1,
            },
            {
                "instrument": {"symbol": _BUY, "type": "OPTION"},
                "side": "BUY",
                "ratioQuantity": 1,
            },
        ],
    }


def _make_client() -> PublicApiClient:
    with (
        patch("public_api_sdk.public_api_client.ApiClient"),
        patch("public_api_sdk.public_api_client.AuthManager"),
    ):
        client = PublicApiClient(
            auth_config=ApiKeyAuthConfig(api_secret_key="test_key"),
            config=PublicApiClientConfiguration(default_account_number=_ACCOUNT),
        )
    client.api_client.post = MagicMock(return_value=_preflight_response())
    return client


def _make_async_client() -> AsyncPublicApiClient:
    with (
        patch("public_api_sdk.async_public_api_client.AsyncApiClient"),
        patch("public_api_sdk.async_public_api_client.AsyncAuthManager"),
    ):
        client = AsyncPublicApiClient(
            auth_config=ApiKeyAuthConfig(api_secret_key="test_key"),
            config=AsyncPublicApiClientConfiguration(default_account_number=_ACCOUNT),
        )
    client.auth_manager.refresh_token_if_needed = AsyncMock()
    client.api_client.post = AsyncMock(return_value=_preflight_response())
    return client


def _sent_body(post: Any) -> Dict[str, Any]:
    path = post.call_args.args[0]
    assert path == _PREFLIGHT_PATH
    body: Dict[str, Any] = post.call_args.kwargs["json_data"]
    return body


# ---------------------------------------------------------------------------
# PreflightMultiLegRequest
# ---------------------------------------------------------------------------


class TestPreflightMultiLegRequest:
    @pytest.mark.parametrize("session", list(EquityMarketSession))
    def test_serializes_when_set(self, session: EquityMarketSession) -> None:
        body = _wire(_preflight_request(equity_market_session=session))
        assert body["equityMarketSession"] == session.value

    def test_omitted_when_none(self) -> None:
        assert "equityMarketSession" not in _wire(_preflight_request())
        assert "equityMarketSession" not in _wire(
            _preflight_request(equity_market_session=None)
        )

    def test_defaults_to_none(self) -> None:
        assert _preflight_request().equity_market_session is None

    def test_accepts_camel_case_and_string(self) -> None:
        request = PreflightMultiLegRequest(
            orderType="LIMIT",
            expiration={"timeInForce": "DAY"},
            quantity=1,
            limitPrice="1.50",
            legs=_legs(),
            equityMarketSession="EXTENDED",
        )
        assert request.equity_market_session is EquityMarketSession.EXTENDED
        assert _wire(request)["equityMarketSession"] == "EXTENDED"

    def test_rejects_unknown_session(self) -> None:
        with pytest.raises(ValidationError):
            _preflight_request(equity_market_session="OVERNIGHT")

    @pytest.mark.parametrize("session", list(EquityMarketSession))
    def test_no_client_side_session_rules(self, session: EquityMarketSession) -> None:
        # Any session is allowed for any leg mix; the API decides what it
        # accepts (extended-hours options aren't live yet).
        for legs in (_legs(), _covered_call_legs()):
            request = _preflight_request(legs=legs, equity_market_session=session)
            assert _wire(request)["equityMarketSession"] == session.value

    def test_rest_of_body_unchanged(self) -> None:
        without = _wire(_preflight_request())
        with_session = _wire(
            _preflight_request(equity_market_session=EquityMarketSession.CORE)
        )
        assert with_session.pop("equityMarketSession") == "CORE"
        assert with_session == without


class TestMultilegOrderRequestUnchanged:
    """The place body has no equityMarketSession in the API spec."""

    def test_field_not_added(self) -> None:
        assert "equity_market_session" not in MultilegOrderRequest.model_fields

    def test_body_never_includes_it(self) -> None:
        request = MultilegOrderRequest(
            order_id="550e8400-e29b-41d4-a716-446655440000",
            type=OrderType.LIMIT,
            expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
            quantity=1,
            limit_price=Decimal("1.50"),
            legs=_legs(),
        )
        assert "equityMarketSession" not in request.model_dump(
            by_alias=True, exclude_none=True
        )


# ---------------------------------------------------------------------------
# Client: perform_multi_leg_preflight_calculation (request object)
# ---------------------------------------------------------------------------


class TestPerformMultiLegPreflight:
    def test_sync_sends_session(self) -> None:
        client = _make_client()
        client.perform_multi_leg_preflight_calculation(
            _preflight_request(equity_market_session=EquityMarketSession.EXTENDED)
        )
        assert _sent_body(client.api_client.post)["equityMarketSession"] == ("EXTENDED")

    def test_sync_omits_session(self) -> None:
        client = _make_client()
        client.perform_multi_leg_preflight_calculation(_preflight_request())
        assert "equityMarketSession" not in _sent_body(client.api_client.post)

    @pytest.mark.asyncio
    async def test_async_sends_session(self) -> None:
        client = _make_async_client()
        await client.perform_multi_leg_preflight_calculation(
            _preflight_request(
                equity_market_session=EquityMarketSession.TWENTY_FOUR_HOURS
            )
        )
        assert _sent_body(client.api_client.post)["equityMarketSession"] == (
            "TWENTY_FOUR_HOURS"
        )

    @pytest.mark.asyncio
    async def test_async_omits_session(self) -> None:
        client = _make_async_client()
        await client.perform_multi_leg_preflight_calculation(_preflight_request())
        assert "equityMarketSession" not in _sent_body(client.api_client.post)


# ---------------------------------------------------------------------------
# Client: preflight_*_spread (keyword arguments)
# ---------------------------------------------------------------------------


def _spread_args(method: str) -> Dict[str, Any]:
    """OSI legs in the strike order each spread method requires."""
    put = "put" in method
    credit = "credit" in method
    low = "AAPL251219{}00190000".format("P" if put else "C")
    high = "AAPL251219{}00195000".format("P" if put else "C")
    # Call credit / put debit sell the lower strike; the others sell the higher.
    sell_low = credit != put
    return {
        "sell_contract_osi": low if sell_low else high,
        "buy_contract_osi": high if sell_low else low,
        "quantity": 1,
        "limit_price": Decimal("1.50"),
    }


class TestSpreadPreflightSync:
    @pytest.mark.parametrize("method", _SPREAD_METHODS)
    def test_session_sent(self, method: str) -> None:
        client = _make_client()
        getattr(client, method)(
            **_spread_args(method),
            equity_market_session=EquityMarketSession.EXTENDED,
        )
        assert _sent_body(client.api_client.post)["equityMarketSession"] == ("EXTENDED")

    @pytest.mark.parametrize("method", _SPREAD_METHODS)
    def test_session_omitted_by_default(self, method: str) -> None:
        client = _make_client()
        getattr(client, method)(**_spread_args(method))
        assert "equityMarketSession" not in _sent_body(client.api_client.post)


class TestSpreadPreflightAsync:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", _SPREAD_METHODS)
    async def test_session_sent(self, method: str) -> None:
        client = _make_async_client()
        await getattr(client, method)(
            **_spread_args(method),
            equity_market_session=EquityMarketSession.CORE,
        )
        assert _sent_body(client.api_client.post)["equityMarketSession"] == "CORE"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", _SPREAD_METHODS)
    async def test_session_omitted_by_default(self, method: str) -> None:
        client = _make_async_client()
        await getattr(client, method)(**_spread_args(method))
        assert "equityMarketSession" not in _sent_body(client.api_client.post)
