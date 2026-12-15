"""Home Assistant finds the integration and reads its manifest."""

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from custom_components.tandoor_groceries.const import DOMAIN


async def test_manifest(hass: HomeAssistant) -> None:
    integration = await async_get_integration(hass, DOMAIN)

    assert integration.name == "Tandoor Groceries"
    assert integration.config_flow is True
    assert integration.manifest["iot_class"] == "local_polling"
    assert integration.manifest["requirements"] == []
    assert integration.version is not None
    assert str(integration.version) == "0.3.3"
