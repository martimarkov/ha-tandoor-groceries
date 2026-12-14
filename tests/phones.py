"""A pretend Home Assistant app on a phone, and the people it belongs to, for the approvers' tests.

Everything here is generic: users ``user-a`` and ``user-b``, phones "Phone A" and "Phone B".
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify
from pytest_homeassistant.common import MockConfigEntry, MockUser, async_mock_service


def add_user(hass: HomeAssistant, user_id: str, name: str) -> MockUser:
    """A Home Assistant user who can approve."""
    return MockUser(id=user_id, name=name).add_to_hass(hass)


def add_phone(
    hass: HomeAssistant,
    device_name: str,
    *,
    friendly_name: str | None = None,
    service: bool = True,
) -> str:
    """A phone with the Home Assistant app; return its device tracker's entity id.

    That is a ``mobile_app`` config entry holding ``device_name``, its device (shown as
    ``friendly_name`` if the user renamed it) and its device tracker. With ``service`` the
    phone's notify service ``mobile_app_<name>`` exists, as it does once the app can be pushed to.
    """
    slug = slugify(device_name)
    entry = MockConfigEntry(
        domain="mobile_app",
        title=device_name,
        data={"device_name": device_name, "webhook_id": f"webhook-{slug}"},
    )
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("mobile_app", f"device-{slug}")},
        name=device_name,
    )
    if friendly_name:
        dr.async_get(hass).async_update_device(device.id, name_by_user=friendly_name)
    tracker = er.async_get(hass).async_get_or_create(
        "device_tracker",
        "mobile_app",
        f"tracker-{slug}",
        config_entry=entry,
        device_id=device.id,
        suggested_object_id=slug,
    )
    if service:
        async_mock_service(hass, "notify", f"mobile_app_{slug}")
    return tracker.entity_id


def add_other_tracker(hass: HomeAssistant, name: str) -> str:
    """A device tracker that isn't a phone with the app (a router's, say); its entity id."""
    entry = MockConfigEntry(domain="router", title=name)
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("router", f"device-{slugify(name)}")},
        name=name,
    )
    return (
        er.async_get(hass)
        .async_get_or_create(
            "device_tracker",
            "router",
            f"tracker-{slugify(name)}",
            config_entry=entry,
            device_id=device.id,
        )
        .entity_id
    )


def add_person(
    hass: HomeAssistant, name: str, user_id: str | None, trackers: list[str]
) -> None:
    """A ``person`` entity as Home Assistant shows it: their user and their device trackers."""
    attributes: dict[str, object] = {"friendly_name": name, "device_trackers": trackers}
    if user_id:
        attributes["user_id"] = user_id
    hass.states.async_set(f"person.{slugify(name)}", "home", attributes)
