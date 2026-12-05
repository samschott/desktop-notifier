import asyncio
import uuid
from unittest.mock import Mock

import pytest
from tenacity import retry, retry_if_result, stop_after_delay, wait_fixed

from desktop_notifier import (
    Button,
    Capability,
    DesktopNotifier,
    Notification,
    ReplyField,
)

from .backends import (
    simulate_button_pressed,
    simulate_clicked,
    simulate_dismissed,
    simulate_replied,
)


@pytest.fixture
def title() -> str:
    return f"Julius Caesar {uuid.uuid4().hex[:8]}"


@retry(
    stop=stop_after_delay(5.0),
    wait=wait_fixed(0.05),
    retry=retry_if_result(lambda called: not called),
    retry_error_callback=lambda _: False,
)
async def wait_for_call(mock: Mock) -> bool:
    """Poll until ``mock`` has been called or the timeout elapses."""
    return mock.called


async def check_supported(notifier: DesktopNotifier, capability: Capability) -> None:
    capabilities = await notifier.get_capabilities()
    if capability not in capabilities:
        pytest.skip(f"{capability} not supported by {notifier} backend")


@pytest.mark.asyncio
async def test_dispatched_callback_called(
    notifier: DesktopNotifier, title: str
) -> None:
    class_handler = Mock()
    notification_handler = Mock()
    notifier.on_dispatched = class_handler
    notification = Notification(
        title=title,
        message="Et tu, Brute?",
        on_dispatched=notification_handler,
    )

    await notifier.send_notification(notification)

    class_handler.assert_not_called()
    notification_handler.assert_called_once()


@pytest.mark.asyncio
async def test_cleared_callback_called(notifier: DesktopNotifier, title: str) -> None:
    await check_supported(notifier, Capability.ON_CLEARED)

    class_handler = Mock()
    notification_handler = Mock()
    notifier.on_cleared = class_handler
    notification = Notification(
        title=title,
        message="Et tu, Brute?",
        on_cleared=notification_handler,
    )

    identifier = await notifier.send_notification(notification)
    await notifier.clear(identifier)
    await wait_for_call(notification_handler)

    class_handler.assert_not_called()
    notification_handler.assert_called_once()


@pytest.mark.asyncio
async def test_cleared_callback_not_dismissed(
    notifier: DesktopNotifier, title: str
) -> None:
    await check_supported(notifier, Capability.ON_CLEARED)

    on_cleared = Mock()
    on_dismissed = Mock()
    notification = Notification(
        title=title,
        message="Et tu, Brute?",
        on_cleared=on_cleared,
        on_dismissed=on_dismissed,
    )

    identifier = await notifier.send_notification(notification)
    await notifier.clear(identifier)
    await wait_for_call(on_cleared)

    on_dismissed.assert_not_called()
    on_cleared.assert_called_once()


@pytest.mark.asyncio
async def test_clicked_callback_called(notifier: DesktopNotifier, title: str) -> None:
    await check_supported(notifier, Capability.ON_CLICKED)

    class_handler = Mock()
    notification_handler = Mock()
    notifier.on_clicked = class_handler
    notification = Notification(
        title=title,
        message="Et tu, Brute?",
        on_clicked=notification_handler,
    )

    identifier = await notifier.send_notification(notification)
    await simulate_clicked(notifier, identifier)
    await wait_for_call(notification_handler)

    class_handler.assert_not_called()
    notification_handler.assert_called_once()


@pytest.mark.asyncio
async def test_clicked_callback_dismissed_not_called(
    notifier: DesktopNotifier, title: str
) -> None:
    """
    Backends such as D-Bus and WinRT emit a closed/dismissed signal whenever a
    notification leaves the screen (including after a click). Ensure that clicking
    only invokes ``on_clicked`` and does not trigger ``on_dismissed``.
    """
    await check_supported(notifier, Capability.ON_CLICKED)

    on_clicked = Mock()
    on_dismissed = Mock()
    notification = Notification(
        title=title,
        message="Et tu, Brute?",
        on_clicked=on_clicked,
        on_dismissed=on_dismissed,
    )

    identifier = await notifier.send_notification(notification)
    await simulate_clicked(notifier, identifier)
    await wait_for_call(on_clicked)
    await asyncio.sleep(0.2)

    on_dismissed.assert_not_called()
    on_clicked.assert_called_once()


@pytest.mark.asyncio
async def test_dismissed_callback_called(notifier: DesktopNotifier, title: str) -> None:
    await check_supported(notifier, Capability.ON_DISMISSED)

    class_handler = Mock()
    notification_handler = Mock()
    notifier.on_dismissed = class_handler
    notification = Notification(
        title=title,
        message="Et tu, Brute?",
        on_dismissed=notification_handler,
    )

    identifier = await notifier.send_notification(notification)
    await simulate_dismissed(notifier, identifier)
    await wait_for_call(notification_handler)

    class_handler.assert_not_called()
    notification_handler.assert_called_once()


@pytest.mark.asyncio
async def test_button_pressed_callback_called(
    notifier: DesktopNotifier, title: str
) -> None:
    await check_supported(notifier, Capability.BUTTONS)

    class_handler = Mock()
    notification_b0_handler = Mock()
    notification_b1_handler = Mock()
    notifier.on_button_pressed = class_handler
    button0 = Button(title="Button 0", on_pressed=notification_b0_handler)
    button1 = Button(title="Button 1", on_pressed=notification_b1_handler)
    notification = Notification(
        title=title,
        message="Et tu, Brute?",
        buttons=(button0, button1),
    )

    identifier = await notifier.send_notification(notification)
    await simulate_button_pressed(notifier, identifier, button1.identifier)
    await wait_for_call(notification_b1_handler)

    class_handler.assert_not_called()
    notification_b0_handler.assert_not_called()
    notification_b1_handler.assert_called_once()


@pytest.mark.asyncio
async def test_replied_callback_called(notifier: DesktopNotifier, title: str) -> None:
    await check_supported(notifier, Capability.REPLY_FIELD)
    class_handler = Mock()
    notification_handler = Mock()

    notifier.on_replied = class_handler
    notification = Notification(
        title=title,
        message="Et tu, Brute?",
        reply_field=ReplyField(on_replied=notification_handler),
    )

    identifier = await notifier.send_notification(notification)
    await simulate_replied(notifier, identifier, "A notification response")
    await wait_for_call(notification_handler)

    class_handler.assert_not_called()
    notification_handler.assert_called_once_with("A notification response")


@pytest.mark.asyncio
async def test_dispatched_fallback_handler_called(
    notifier: DesktopNotifier, title: str
) -> None:
    class_handler = Mock()
    notifier.on_dispatched = class_handler
    notification = Notification(title=title, message="Et tu, Brute?")

    identifier = await notifier.send_notification(notification)

    class_handler.assert_called_once_with(identifier)


@pytest.mark.asyncio
async def test_cleared_fallback_handler_called(
    notifier: DesktopNotifier, title: str
) -> None:
    await check_supported(notifier, Capability.ON_CLEARED)

    class_handler = Mock()
    notifier.on_cleared = class_handler
    notification = Notification(title=title, message="Et tu, Brute?")

    identifier = await notifier.send_notification(notification)
    await notifier.clear(identifier)
    await wait_for_call(class_handler)

    class_handler.assert_called_once_with(identifier)


@pytest.mark.asyncio
async def test_clicked_fallback_handler_called(
    notifier: DesktopNotifier, title: str
) -> None:
    await check_supported(notifier, Capability.ON_CLICKED)

    class_handler = Mock()
    notifier.on_clicked = class_handler
    notification = Notification(title=title, message="Et tu, Brute?")

    identifier = await notifier.send_notification(notification)
    await simulate_clicked(notifier, identifier)
    await wait_for_call(class_handler)

    class_handler.assert_called_once_with(identifier)


@pytest.mark.asyncio
async def test_dismissed_fallback_handler_called(
    notifier: DesktopNotifier, title: str
) -> None:
    await check_supported(notifier, Capability.ON_DISMISSED)

    class_handler = Mock()
    notifier.on_dismissed = class_handler
    notification = Notification(title=title, message="Et tu, Brute?")

    identifier = await notifier.send_notification(notification)
    await simulate_dismissed(notifier, identifier)
    await wait_for_call(class_handler)

    class_handler.assert_called_once_with(identifier)


@pytest.mark.asyncio
async def test_button_pressed_fallback_handler_called(
    notifier: DesktopNotifier, title: str
) -> None:
    await check_supported(notifier, Capability.BUTTONS)

    class_handler = Mock()
    notifier.on_button_pressed = class_handler
    button0 = Button(title="Button 1")
    button1 = Button(title="Button 2")
    notification = Notification(
        title=title,
        message="Et tu, Brute?",
        buttons=(button0, button1),
    )

    identifier = await notifier.send_notification(notification)
    await simulate_button_pressed(notifier, identifier, button1.identifier)
    await wait_for_call(class_handler)

    class_handler.assert_called_once_with(identifier, button1.identifier)


@pytest.mark.asyncio
async def test_replied_fallback_handler_called(
    notifier: DesktopNotifier, title: str
) -> None:
    await check_supported(notifier, Capability.REPLY_FIELD)

    class_handler = Mock()
    notifier.on_replied = class_handler
    notification = Notification(
        title=title,
        message="Et tu, Brute?",
        reply_field=ReplyField(),
    )

    identifier = await notifier.send_notification(notification)
    await simulate_replied(notifier, identifier, "A notification response")
    await wait_for_call(class_handler)

    class_handler.assert_called_once_with(identifier, "A notification response")
