"""The phones to offer an approver in the options (the approver form in ``config_flow.py``).

The Home Assistant app on a phone is a ``mobile_app`` config entry, and its notify service is
``notify.mobile_app_<the device's name>``. Home Assistant's own rule, from
``homeassistant/components/mobile_app/notify.py`` and ``notify/legacy.py``: the service name is
``slugify(f"mobile_app_{device_name}")``, with ``device_name`` as the entry stores it
(``entry.data["device_name"]``), so a phone named "Phone A" gets ``mobile_app_phone_a``.

A person's own phones are found from the Home Assistant user: the ``person`` entity whose
``user_id`` attribute is the user, its ``device_trackers`` attribute, each tracker's entity in the
entity registry, that entity's device, and a ``mobile_app`` config entry on that device. Only a
phone whose notify service exists now is offered. The person may have none (not linked to a
phone, or the phone has no notification service yet); then every ``mobile_app`` service is offered,
so choosing a phone is never a dead end.

``phone_choices`` is what the form uses: the list to choose from, and what it starts on.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify

from .options import notify_name

MOBILE_APP = "mobile_app"
"""The integration of the Home Assistant app, and the start of its notify services' names."""
DEVICE_NAME = "device_name"
"""The key in a ``mobile_app`` config entry's data that holds the phone's name."""
NOTIFY = "notify"
PERSON = "person"


@dataclass(frozen=True, slots=True)
class Phone:
    """A phone to choose from: its notify service (without ``notify.``) and what to call it."""

    service: str
    label: str


@dataclass(frozen=True, slots=True)
class PhoneChoices:
    """What the approver's form offers."""

    phones: tuple[Phone, ...]
    """The phones to choose from, in the order to show them."""
    suggested: str | None
    """The service the form starts on, or None for no phone."""
    own: bool
    """Whether ``phones`` are the person's own (False: every phone with the app)."""


def notify_service_for(device_name: str) -> str:
    """The notify service of the app on a phone, without ``notify.``: what mobile_app registers."""
    return slugify(f"{MOBILE_APP}_{device_name}")


def _label(device: dr.DeviceEntry | None, fallback: str) -> str:
    """A device's name as Home Assistant shows it: the user's own name for it, else its name."""
    return (device and (device.name_by_user or device.name)) or fallback


def registered_phones(hass: HomeAssistant) -> dict[str, Phone]:
    """Every ``mobile_app`` config entry's phone, by the entry's id."""
    devices = dr.async_get(hass)
    phones: dict[str, Phone] = {}
    for entry in hass.config_entries.async_entries(MOBILE_APP):
        device_name = entry.data.get(DEVICE_NAME)
        if not isinstance(device_name, str) or not device_name.strip():
            continue
        device = next(iter(dr.async_entries_for_config_entry(devices, entry.entry_id)), None)
        phones[entry.entry_id] = Phone(
            notify_service_for(device_name), _label(device, device_name)
        )
    return phones


def _persons(hass: HomeAssistant, user_id: str) -> list[State]:
    """The ``person`` entities (as states) linked to this Home Assistant user."""
    return [
        state
        for state in hass.states.async_all(PERSON)
        if state.attributes.get("user_id") == user_id
    ]


def person_name(hass: HomeAssistant, user_id: str) -> str | None:
    """The name of the person linked to this user, if there is one."""
    for state in _persons(hass, user_id):
        name = state.attributes.get("friendly_name") or state.name
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def own_phones(hass: HomeAssistant, user_id: str) -> list[Phone]:
    """The phones linked to this user's person, in the order of the person's device trackers.

    Each is a ``mobile_app`` device behind one of the person's device trackers. Whether its
    notify service exists is not checked here.
    """
    registered = registered_phones(hass)
    entities, devices = er.async_get(hass), dr.async_get(hass)
    found: dict[str, Phone] = {}
    for person in _persons(hass, user_id):
        trackers = person.attributes.get("device_trackers")
        for tracker in trackers if isinstance(trackers, list | tuple) else ():
            entity = entities.async_get(tracker) if isinstance(tracker, str) else None
            device = devices.async_get(entity.device_id) if entity and entity.device_id else None
            for entry_id in device.config_entries if device else ():
                if phone := registered.get(entry_id):
                    found.setdefault(phone.service, phone)
    return list(found.values())


def phone_choices(hass: HomeAssistant, user_id: str, saved: Any = None) -> PhoneChoices:
    """The phones to offer this approver, and which one the form starts on.

    The person's own phones whose notify service exists; with none, every ``mobile_app`` notify
    service there is (labelled with the phone's name where Home Assistant knows it). The saved
    phone, if there is one, is always among them and is what the form starts on, even when it
    isn't a phone Home Assistant knows any more: it stays until someone changes it. Without a
    saved phone, a person with exactly one phone starts on that one.
    """
    services: Mapping[str, Any] = hass.services.async_services_for_domain(NOTIFY)
    names = {phone.service: phone.label for phone in registered_phones(hass).values()}
    own = [phone for phone in own_phones(hass, user_id) if phone.service in services]
    phones = list(own) or sorted(
        (
            Phone(service, names.get(service, service))
            for service in services
            if service.startswith(f"{MOBILE_APP}_")
        ),
        key=lambda phone: (phone.label.casefold(), phone.service),
    )
    current = notify_name(saved)
    if current and current not in {phone.service for phone in phones}:
        phones.append(Phone(current, names.get(current, current)))
    suggested = current or (own[0].service if len(own) == 1 else None)
    return PhoneChoices(tuple(phones), suggested, own=bool(own))
