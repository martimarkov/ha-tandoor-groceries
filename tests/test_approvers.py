"""The phones offered to an approver (approvers.py): a person's own, else every phone."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.components.notify.legacy import BaseNotificationService
from pytest_homeassistant.common import async_mock_service

from custom_components.tandoor_groceries.approvers import (
    Phone,
    notify_service_for,
    own_phones,
    person_name,
    phone_choices,
)

from .phones import add_other_tracker, add_person, add_phone


@pytest.mark.parametrize(
    ("device_name", "service"),
    [
        ("Phone A", "mobile_app_phone_a"),
        ("phone-b", "mobile_app_phone_b"),
        ("Phone A's Pro 13", "mobile_app_phone_a_s_pro_13"),
        ("  Phone   C  ", "mobile_app_phone_c"),
        ("Téléphone", "mobile_app_telephone"),
    ],
)
async def test_the_notify_service_is_what_home_assistant_registers(
    hass: HomeAssistant, device_name: str, service: str
) -> None:
    """The mobile app's own notify platform registers ``mobile_app_`` and the slugified name.

    Its platform can't be loaded here (the app's package wants numpy), so this runs Home
    Assistant's notify base class, which does the registering, with what the app gives it: the
    integration's name as the prefix and the stored ``device_name`` as the target.
    """

    class Phones(BaseNotificationService):
        @property
        def targets(self) -> dict[str, str]:
            return {device_name: "webhook-id"}

    async def nothing(*args: Any, **kwargs: Any) -> None:
        return None

    notifier = Phones()
    notifier.async_send_message = nothing  # type: ignore[method-assign]
    await notifier.async_setup(hass, "mobile_app", "mobile_app")
    await notifier.async_register_services()

    registered = set(hass.services.async_services_for_domain("notify")) - {"mobile_app"}
    assert registered == {service}
    assert notify_service_for(device_name) == service


async def test_a_persons_phones_are_those_behind_their_device_trackers(
    hass: HomeAssistant,
) -> None:
    phone_a = add_phone(hass, "Phone A")
    phone_b = add_phone(hass, "Phone B", friendly_name="User A's second phone")
    add_phone(hass, "Phone C")  # somebody else's
    router = add_other_tracker(hass, "Laptop")
    add_person(hass, "Person A", "user-a", [router, phone_b, phone_a, "device_tracker.gone"])
    add_person(hass, "Person B", "user-b", [])

    # In the order of the person's trackers; the router's isn't a phone with the app, and the
    # tracker that is in no registry is skipped. A device renamed by the user shows that name.
    assert own_phones(hass, "user-a") == [
        Phone("mobile_app_phone_b", "User A's second phone"),
        Phone("mobile_app_phone_a", "Phone A"),
    ]
    assert own_phones(hass, "user-b") == []
    assert own_phones(hass, "user-c") == []


async def test_a_person_with_no_user_is_nobodys(hass: HomeAssistant) -> None:
    add_person(hass, "Person A", None, [add_phone(hass, "Phone A")])

    assert own_phones(hass, "user-a") == []
    assert person_name(hass, "user-a") is None


async def test_the_person_s_name(hass: HomeAssistant) -> None:
    add_person(hass, "Person A", "user-a", [])

    assert person_name(hass, "user-a") == "Person A"
    assert person_name(hass, "user-b") is None


async def test_a_person_with_one_phone_starts_on_it(hass: HomeAssistant) -> None:
    add_person(hass, "Person A", "user-a", [add_phone(hass, "Phone A")])
    add_phone(hass, "Phone B")

    choices = phone_choices(hass, "user-a")

    assert choices.own is True
    assert choices.phones == (Phone("mobile_app_phone_a", "Phone A"),)
    assert choices.suggested == "mobile_app_phone_a"


async def test_a_person_with_two_phones_starts_on_none(hass: HomeAssistant) -> None:
    phones = [add_phone(hass, "Phone A"), add_phone(hass, "Phone B")]
    add_person(hass, "Person A", "user-a", phones)

    choices = phone_choices(hass, "user-a")

    assert [p.service for p in choices.phones] == ["mobile_app_phone_a", "mobile_app_phone_b"]
    assert choices.suggested is None


async def test_only_phones_with_a_notify_service_are_offered(hass: HomeAssistant) -> None:
    """A phone whose app can't be pushed to yet has no service: choosing it would send nowhere."""
    phones = [add_phone(hass, "Phone A", service=False), add_phone(hass, "Phone B")]
    add_person(hass, "Person A", "user-a", phones)

    choices = phone_choices(hass, "user-a")

    assert choices.phones == (Phone("mobile_app_phone_b", "Phone B"),)
    assert choices.suggested == "mobile_app_phone_b"


async def test_with_no_phone_of_their_own_every_phone_is_offered(hass: HomeAssistant) -> None:
    add_phone(hass, "Phone B")
    add_phone(hass, "Phone A")
    add_phone(hass, "Phone C", service=False)
    add_other_tracker(hass, "Laptop")
    async_mock_service(hass, "notify", "persistent_notification")
    async_mock_service(hass, "notify", "mobile_app_old_phone")  # no config entry any more
    add_person(hass, "Person A", "user-a", [])

    choices = phone_choices(hass, "user-a")

    # By label; a service no config entry explains is labelled with its name; other notify
    # services aren't phones.
    assert choices.own is False
    assert choices.phones == (
        Phone("mobile_app_old_phone", "mobile_app_old_phone"),
        Phone("mobile_app_phone_a", "Phone A"),
        Phone("mobile_app_phone_b", "Phone B"),
    )
    # Nothing says whose they are, so none is chosen for them, however few there are.
    assert choices.suggested is None


async def test_every_phone_is_offered_to_a_user_with_no_person_at_all(
    hass: HomeAssistant,
) -> None:
    add_phone(hass, "Phone A")

    choices = phone_choices(hass, "user-a")

    assert choices.phones == (Phone("mobile_app_phone_a", "Phone A"),)
    assert choices.suggested is None


async def test_nothing_to_offer_is_not_an_error(hass: HomeAssistant) -> None:
    assert phone_choices(hass, "user-a").phones == ()
    assert phone_choices(hass, "user-a").suggested is None


async def test_a_saved_phone_is_the_one_to_start_on(hass: HomeAssistant) -> None:
    phones = [add_phone(hass, "Phone A"), add_phone(hass, "Phone B")]
    add_person(hass, "Person A", "user-a", phones)

    assert phone_choices(hass, "user-a", "mobile_app_phone_b").suggested == "mobile_app_phone_b"
    assert phone_choices(hass, "user-a", "notify.mobile_app_phone_b").suggested == (
        "mobile_app_phone_b"
    )
    assert len(phone_choices(hass, "user-a", "mobile_app_phone_b").phones) == 2


async def test_a_saved_phone_beats_the_only_phone(hass: HomeAssistant) -> None:
    add_person(hass, "Person A", "user-a", [add_phone(hass, "Phone A")])
    add_phone(hass, "Phone B")

    choices = phone_choices(hass, "user-a", "mobile_app_phone_b")

    # Phone B isn't theirs, but it was saved, so it stays and is what the form starts on.
    assert choices.suggested == "mobile_app_phone_b"
    assert choices.phones == (
        Phone("mobile_app_phone_a", "Phone A"),
        Phone("mobile_app_phone_b", "Phone B"),
    )


async def test_a_saved_phone_that_is_gone_stays_to_choose(hass: HomeAssistant) -> None:
    add_person(hass, "Person A", "user-a", [add_phone(hass, "Phone A")])

    choices = phone_choices(hass, "user-a", "mobile_app_lost_phone")

    assert choices.phones == (
        Phone("mobile_app_phone_a", "Phone A"),
        Phone("mobile_app_lost_phone", "mobile_app_lost_phone"),
    )
    assert choices.suggested == "mobile_app_lost_phone"
    # Also when there was nothing else to offer.
    add_person(hass, "Person B", "user-b", [])
    assert phone_choices(hass, "user-b", "mobile_app_lost_phone").phones[-1] == Phone(
        "mobile_app_lost_phone", "mobile_app_lost_phone"
    )


async def test_every_phone_is_labelled_with_the_name_its_device_has_been_given(
    hass: HomeAssistant,
) -> None:
    add_phone(hass, "Phone A", friendly_name="Kitchen phone")

    assert phone_choices(hass, "user-a").phones == (
        Phone("mobile_app_phone_a", "Kitchen phone"),
    )
