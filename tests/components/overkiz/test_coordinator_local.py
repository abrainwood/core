"""Tests for the Overkiz coordinator against a Local API gateway."""

from datetime import timedelta
from unittest.mock import Mock

from aiohttp import ClientConnectorError, ServerDisconnectedError
from attrs import evolve
from freezegun.api import FrozenDateTimeFactory
from pyoverkiz.enums import APIType
from pyoverkiz.exceptions import NotAuthenticatedError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.overkiz.const import (
    TOKEN_REJECTED_GRACE,
    UPDATE_INTERVAL_LOCAL,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from .conftest import MockOverkizClient, SetupOverkizIntegration
from .helpers import TOKEN_REJECTED_RECORD, flow_sources, overkiz_log_records
from .test_coordinator import TEMPERATURE_SENSOR


@pytest.fixture
def mock_config_entry(
    mock_rexel_local_config_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Return a Local API config entry."""
    return mock_rexel_local_config_entry


@pytest.fixture
def mock_client() -> MockOverkizClient:
    """Return a mock client connected through the Local API."""
    client = MockOverkizClient()
    client.server_config = evolve(client.server_config, api_type=APIType.LOCAL)
    return client


async def tick(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    delay: timedelta = UPDATE_INTERVAL_LOCAL,
) -> None:
    """Advance time and let the coordinator refresh."""
    freezer.tick(delay)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_gateway_rejecting_the_token_briefly_recovers(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A rebooting local gateway rejects the token for a while, then accepts it."""
    entry = await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    initial_state = hass.states.get(TEMPERATURE_SENSOR.entity_id).state
    mock_client.fetch_events.side_effect = [NotAuthenticatedError] * 3 + [[]]

    await tick(hass, freezer)

    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == STATE_UNAVAILABLE
    assert overkiz_log_records(caplog) == [TOKEN_REJECTED_RECORD]

    for _ in range(3):
        await tick(hass, freezer)

    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == initial_state
    assert entry.state is ConfigEntryState.LOADED
    assert flow_sources(hass) == []


async def test_gateway_rejecting_the_token_for_good_starts_reauth(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A token the local gateway keeps rejecting is eventually a reauth."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    mock_client.fetch_events.side_effect = NotAuthenticatedError

    await tick(hass, freezer)
    await tick(hass, freezer, TOKEN_REJECTED_GRACE - timedelta(seconds=1))

    assert flow_sources(hass) == []

    await tick(hass, freezer)

    assert flow_sources(hass) == [SOURCE_REAUTH]
    assert overkiz_log_records(caplog) == [TOKEN_REJECTED_RECORD]


async def test_gateway_accepting_the_token_restarts_the_grace_period(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Rejections separated by a success do not add up to a reauth."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    mock_client.fetch_events.reset_mock()
    mock_client.fetch_events.side_effect = [
        NotAuthenticatedError,
        [],
        NotAuthenticatedError,
    ]

    await tick(hass, freezer)
    await tick(hass, freezer)
    await tick(hass, freezer, TOKEN_REJECTED_GRACE - timedelta(seconds=1))

    assert mock_client.fetch_events.await_count == 3
    assert flow_sources(hass) == []


async def test_gateway_unreachable_between_rejections_restarts_the_grace_period(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Rejections separated by an outage do not add up to a reauth."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    mock_client.fetch_events.reset_mock()
    mock_client.fetch_events.side_effect = [
        NotAuthenticatedError,
        ClientConnectorError(Mock(), Mock()),
        NotAuthenticatedError,
    ]

    await tick(hass, freezer)
    await tick(hass, freezer, TOKEN_REJECTED_GRACE + timedelta(seconds=1))
    await tick(hass, freezer, TOKEN_REJECTED_GRACE + timedelta(seconds=1))

    assert mock_client.fetch_events.await_count == 3
    assert flow_sources(hass) == []


async def test_gateway_rejecting_the_token_on_reconnect_keeps_polling(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A gateway dropping connections is not yet accepting the token again."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    initial_state = hass.states.get(TEMPERATURE_SENSOR.entity_id).state
    mock_client.fetch_events.side_effect = ServerDisconnectedError
    mock_client.login.side_effect = NotAuthenticatedError

    await tick(hass, freezer)

    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == STATE_UNAVAILABLE
    assert overkiz_log_records(caplog) == [TOKEN_REJECTED_RECORD]
    assert flow_sources(hass) == []

    mock_client.fetch_events.side_effect = None
    mock_client.fetch_events.return_value = []
    mock_client.login.side_effect = None
    await tick(hass, freezer)

    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == initial_state


async def test_gateway_rejecting_the_token_on_reconnect_for_good_starts_reauth(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A token still rejected on reconnect after the grace period is a reauth."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    mock_client.fetch_events.side_effect = ServerDisconnectedError
    mock_client.login.side_effect = NotAuthenticatedError

    await tick(hass, freezer)
    await tick(hass, freezer, TOKEN_REJECTED_GRACE + timedelta(seconds=1))

    assert flow_sources(hass) == [SOURCE_REAUTH]
