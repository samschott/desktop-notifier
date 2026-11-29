from __future__ import annotations

import logging
from unittest.mock import AsyncMock, Mock

import pytest

from desktop_notifier.backends.dummy import DummyNotificationCenter
from desktop_notifier.common import Button, Capability, Notification, ReplyField


@pytest.mark.asyncio
async def test_dummy_backend_lifecycle() -> None:
    backend = DummyNotificationCenter("TestApp")

    assert await backend.request_authorisation() is True
    assert await backend.has_authorisation() is True
    assert await backend.get_capabilities() == frozenset()
    assert await backend.get_current_notifications() == []

    n0 = Notification(title="One", message="First")
    n1 = Notification(title="Two", message="Second")
    await backend.send(n0)
    await backend.send(n1)

    assert await backend.get_current_notifications() == [n0.identifier, n1.identifier]

    await backend.clear(n0.identifier)
    assert await backend.get_current_notifications() == [n1.identifier]

    await backend.clear_all()
    assert await backend.get_current_notifications() == []


@pytest.mark.asyncio
async def test_get_capabilities_caches_empty_result() -> None:
    backend = DummyNotificationCenter("TestApp")
    spy = AsyncMock(return_value=frozenset())
    backend._get_capabilities = spy  # type: ignore[method-assign]

    first = await backend.get_capabilities()
    second = await backend.get_capabilities()

    assert first == frozenset()
    assert second == frozenset()
    spy.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_capabilities_caches_non_empty_result() -> None:
    backend = DummyNotificationCenter("TestApp")
    expected = frozenset({Capability.TITLE, Capability.MESSAGE})
    spy = AsyncMock(return_value=expected)
    backend._get_capabilities = spy  # type: ignore[method-assign]

    assert await backend.get_capabilities() == expected
    assert await backend.get_capabilities() == expected
    spy.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_logs_warning_and_does_not_cache_on_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    backend = DummyNotificationCenter("TestApp")
    backend._send = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeError("boom")
    )

    on_dispatched = Mock()
    class_dispatched = Mock()
    backend.on_dispatched = class_dispatched

    notification = Notification(
        title="Fail",
        message="Should fail",
        on_dispatched=on_dispatched,
    )

    with caplog.at_level(logging.WARNING):
        await backend.send(notification)

    assert "Notification failed" in caplog.text
    assert await backend.get_current_notifications() == []
    on_dispatched.assert_not_called()
    class_dispatched.assert_not_called()


@pytest.mark.asyncio
async def test_handle_callbacks_edge_cases() -> None:
    backend = DummyNotificationCenter("TestApp")

    # No handlers registered anywhere: all handle_* calls should be safe no-ops.
    backend.handle_dispatched("unknown")
    backend.handle_clicked("unknown")
    backend.handle_dismissed("unknown")
    backend.handle_replied("unknown", "hi")
    backend.handle_button("unknown", "btn-1")

    # Unknown notification ID falls back to class-level handlers (e.g. after restart).
    on_dispatched = Mock()
    on_clicked = Mock()
    on_dismissed = Mock()
    on_replied = Mock()
    on_button = Mock()

    backend.on_dispatched = on_dispatched
    backend.on_clicked = on_clicked
    backend.on_dismissed = on_dismissed
    backend.on_replied = on_replied
    backend.on_button_pressed = on_button

    backend.handle_dispatched("stale-id")
    backend.handle_clicked("stale-id")
    backend.handle_dismissed("stale-id")
    backend.handle_replied("stale-id", "hello")
    backend.handle_button("stale-id", "btn-x")

    on_dispatched.assert_called_once_with("stale-id")
    on_clicked.assert_called_once_with("stale-id")
    on_dismissed.assert_called_once_with("stale-id")
    on_replied.assert_called_once_with("stale-id", "hello")
    on_button.assert_called_once_with("stale-id", "btn-x")


@pytest.mark.asyncio
async def test_handle_button_and_reply_fallbacks_on_cached_notification() -> None:
    backend = DummyNotificationCenter("TestApp")
    class_button = Mock()
    class_replied = Mock()
    backend.on_button_pressed = class_button
    backend.on_replied = class_replied

    # Button ID not in notification.buttons_dict falls back to class handler.
    btn_pressed = Mock()
    n_buttons = Notification(
        title="Buttons",
        message="Choose",
        buttons=(Button(title="Yes", identifier="yes", on_pressed=btn_pressed),),
    )
    await backend.send(n_buttons)
    backend.handle_button(n_buttons.identifier, "unknown-btn")
    btn_pressed.assert_not_called()
    class_button.assert_called_once_with(n_buttons.identifier, "unknown-btn")

    # Reply on notification without reply_field falls back to class handler.
    n_no_reply = Notification(title="No reply", message="Text")
    await backend.send(n_no_reply)
    backend.handle_replied(n_no_reply.identifier, "reply text")
    class_replied.assert_called_once_with(n_no_reply.identifier, "reply text")

    # Reply with reply_field whose on_replied is None also falls back.
    n_reply_no_cb = Notification(
        title="Reply",
        message="Text",
        reply_field=ReplyField(on_replied=None),
    )
    await backend.send(n_reply_no_cb)
    backend.handle_replied(n_reply_no_cb.identifier, "reply 2")
    class_replied.assert_called_with(n_reply_no_cb.identifier, "reply 2")


@pytest.mark.asyncio
async def test_handle_removes_notification_from_cache_preventing_double_callback() -> (
    None
):
    backend = DummyNotificationCenter("TestApp")
    on_clicked = Mock()
    on_dismissed = Mock()
    notification = Notification(
        title="Once",
        message="Only once",
        on_clicked=on_clicked,
        on_dismissed=on_dismissed,
    )

    await backend.send(notification)
    backend.handle_clicked(notification.identifier)
    backend.handle_dismissed(notification.identifier)

    on_clicked.assert_called_once()
    on_dismissed.assert_not_called()
    assert await backend.get_current_notifications() == []
