from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass

from tenacity import (
    Retrying,
    retry,
    retry_if_exception_type,
    retry_if_result,
    stop_after_attempt,
    stop_after_delay,
    wait_fixed,
)
from uiautomation import uiautomation as auto

from desktop_notifier import DesktopNotifier
from desktop_notifier.backends.winrt import WinRTDesktopNotifier
from desktop_notifier.common import Notification

if sys.platform == "win32":
    from _ctypes import COMError

    _ACTION_CENTER_HOTKEY = (
        "{Win}n" if sys.getwindowsversion().build >= 22000 else "{Win}a"
    )
else:
    COMError = OSError
    _ACTION_CENTER_HOTKEY = "{Win}n"

_UIA_ERRORS = (COMError, LookupError, OSError)
_CONTROL_SEARCH_DEPTH = 15
_TOAST_SEARCH_DEPTH = 30
_BANNER_TIMEOUT = 5.0
_ACTION_CENTER_TIMEOUT = 4.0
_SEND_KEYS_ESCAPE = str.maketrans({"{": "{{}", "}": "{}}"})
_TOAST_CONTAINER_IDS = {
    "NormalToastView",
    "FlexibleNormalToastView",
    "PriorityToastView",
}
_FLYOUT_WINDOW_CLASSES = {
    "Windows.UI.Core.CoreWindow",
    "XamlExplorerHostIslandWindow",
    "ControlCenterWindow",
}

auto.Logger.SetLogFile("")
auto.SetGlobalSearchTimeout(2.0)
auto.MAX_MOVE_SECOND = 0.05


@dataclass(frozen=True)
class ToastView:
    """UI Automation handle for a rendered Windows toast notification card."""

    container: auto.Control
    title_control: auto.TextControl

    def _is_closed(self) -> bool:
        try:
            return not self.title_control.Exists(
                maxSearchSeconds=0, searchIntervalSeconds=0
            )
        except _UIA_ERRORS:
            # Destroying a popup banner's CoreWindow invalidates searchFromControl.
            return True

    @retry(
        stop=stop_after_delay(0.8),
        wait=wait_fixed(0.05),
        retry=retry_if_result(lambda closed: not closed),
        retry_error_callback=lambda _: False,
    )
    def _wait_until_closed(self) -> bool:
        return self._is_closed()

    def _act_until_closed(self, action: Callable[[], None]) -> None:
        for attempt in Retrying(
            stop=stop_after_attempt(4),
            wait=wait_fixed(0.1),
            retry=retry_if_exception_type((*_UIA_ERRORS, RuntimeError, TimeoutError)),
            reraise=True,
        ):
            with attempt:
                if not self._is_closed():
                    action()
                if not self._wait_until_closed():
                    raise TimeoutError("Toast did not close after interaction")

    def _expand_if_needed(self, target: auto.Control) -> None:
        if target.Exists(maxSearchSeconds=0.2, searchIntervalSeconds=0.05):
            return
        if _is_visible(self.title_control):
            _hover(self.title_control)
        expand_btn = self.container.ButtonControl(
            searchDepth=_CONTROL_SEARCH_DEPTH, AutomationId="ExpandCollapseButton"
        )
        if not expand_btn.Exists(maxSearchSeconds=0.3, searchIntervalSeconds=0.05):
            return
        if _is_visible(expand_btn):
            expand_btn.Click(simulateMove=True, waitTime=0.2)
            return
        invoke = expand_btn.GetInvokePattern()
        if invoke is not None:
            invoke.Invoke(waitTime=0.2)

    def click_body(self) -> None:
        # Click left-of-center to stay clear of right-aligned ToastPeekRegion buttons.
        self._act_until_closed(lambda: _click(self.title_control, ratio_x=0.35))

    def click_button(self, name: str) -> None:
        def _press_once() -> None:
            button = self.container.ButtonControl(
                searchDepth=_CONTROL_SEARCH_DEPTH, Name=name
            )
            self._expand_if_needed(button)
            _click(button)

        self._act_until_closed(_press_once)

    def dismiss(self) -> None:
        attempts = 0

        def _dismiss_once() -> None:
            nonlocal attempts
            attempts += 1
            # Hover over the toast and wait for ToastPeekRegion / list item to reveal
            # DismissButton before clicking it.
            if _is_visible(self.title_control):
                _hover(self.title_control)
            dismiss_btn = self.container.ButtonControl(
                searchDepth=_CONTROL_SEARCH_DEPTH, AutomationId="DismissButton"
            )
            visible = _wait_until_visible(dismiss_btn, timeout=0.5)
            if visible and attempts < 3:
                _click(dismiss_btn)
                return
            invoke = dismiss_btn.GetInvokePattern()
            if invoke is not None and invoke.Invoke(waitTime=0.1):
                return
            _click(dismiss_btn)

        self._act_until_closed(_dismiss_once)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_fixed(0.1),
        retry=retry_if_exception_type((*_UIA_ERRORS, RuntimeError)),
        reraise=True,
    )
    def fill_reply(self, reply: str) -> None:
        edit_ctrl = self.container.EditControl(searchDepth=_CONTROL_SEARCH_DEPTH)
        self._expand_if_needed(edit_ctrl)
        if not _is_visible(edit_ctrl):
            raise RuntimeError("Reply text box is not visible")
        edit_ctrl.Click(simulateMove=True, waitTime=0.05)
        edit_ctrl.SendKeys("{Ctrl}a{Delete}", waitTime=0.05)
        if reply:
            edit_ctrl.SendKeys(
                reply.translate(_SEND_KEYS_ESCAPE), interval=0.01, waitTime=0.15
            )
        value_pattern = edit_ctrl.GetValuePattern()
        if value_pattern is not None and value_pattern.Value != reply:
            raise RuntimeError("Reply text did not match after SendKeys")


def _get_notification(notifier: DesktopNotifier, identifier: str) -> Notification:
    assert isinstance(notifier._backend, WinRTDesktopNotifier)
    return notifier._backend._notification_cache[identifier]


def _is_visible(control: auto.Control) -> bool:
    if control.IsOffscreen:
        return False
    rect = control.BoundingRectangle
    return bool(rect.width() > 0 and rect.height() > 0)


def _wait_until_visible(control: auto.Control, *, timeout: float) -> bool:
    @retry(
        stop=stop_after_delay(timeout),
        wait=wait_fixed(0.05),
        retry=(
            retry_if_exception_type(_UIA_ERRORS)
            | retry_if_result(lambda visible: not visible)
        ),
        retry_error_callback=lambda _: False,
    )
    def _poll() -> bool:
        return control.Exists(0, 0) and _is_visible(control)

    return _poll()


def _hover(control: auto.Control) -> None:
    point = control.MoveCursorToMyCenter(simulateMove=True)
    if point is not None:
        screen_w, screen_h = auto.GetScreenSize()
        auto.mouse_event(
            auto.MouseEventFlag.Move | auto.MouseEventFlag.Absolute,
            point[0] * 65535 // screen_w,
            point[1] * 65535 // screen_h,
            0,
            0,
        )


def _click(control: auto.Control, *, ratio_x: float = 0.5) -> None:
    if not _is_visible(control):
        raise RuntimeError(
            f"Toast control {control.Name!r} ({control.AutomationId!r}) is not visible"
        )
    control.Click(ratioX=ratio_x, simulateMove=True, waitTime=0.1)


def _is_list_item(control: auto.Control, _depth: int) -> bool:
    return bool(
        control.ControlType
        in (auto.ControlType.ListItemControl, auto.ControlType.DataItemControl)
        or control.ClassName == "NotificationListViewItem"
    )


def _visible_flyout_handles() -> set[int]:
    handles: set[int] = set()
    with suppress(*_UIA_ERRORS):
        for child in auto.GetRootControl().GetChildren():
            with suppress(*_UIA_ERRORS):
                if child.ClassName in _FLYOUT_WINDOW_CLASSES and not child.IsOffscreen:
                    handles.add(child.NativeWindowHandle)
    return handles


def _close_action_center(pre_open_handles: set[int]) -> None:
    if not (_visible_flyout_handles() - pre_open_handles):
        return
    auto.SendKeys("{Esc}", waitTime=0.3)
    if _visible_flyout_handles() - pre_open_handles:
        auto.SendKeys(_ACTION_CENTER_HOTKEY, waitTime=0.3)


def _wait_for_toast(
    title: str,
    *,
    timeout: float,
    action_center_only: bool = False,
) -> ToastView | None:
    @retry(
        stop=stop_after_delay(timeout),
        wait=wait_fixed(0.1),
        retry=(
            retry_if_exception_type(_UIA_ERRORS)
            | retry_if_result(lambda res: res is None)
        ),
        retry_error_callback=lambda _: None,
    )
    def _poll() -> ToastView | None:
        for win in auto.GetRootControl().GetChildren():
            if win.ClassName not in _FLYOUT_WINDOW_CLASSES or not _is_visible(win):
                continue
            title_ctrl = win.TextControl(
                searchDepth=_TOAST_SEARCH_DEPTH,
                Name=title,
                Compare=lambda ctrl, _: _is_visible(ctrl),
            )
            if not title_ctrl.Exists(maxSearchSeconds=0, searchIntervalSeconds=0):
                continue
            list_item = title_ctrl.GetAncestorControl(_is_list_item)
            if action_center_only and list_item is None:
                continue
            container = (
                list_item
                or title_ctrl.GetAncestorControl(
                    lambda ctrl, _: ctrl.AutomationId in _TOAST_CONTAINER_IDS
                )
                or win
            )
            return ToastView(container=container, title_control=title_ctrl)
        return None

    return _poll()


@contextmanager
def _with_toast(title: str, *, action_center_only: bool = False) -> Iterator[ToastView]:
    """
    Locate a rendered Windows toast by ``title`` (opening Notification / Action
    Center as a fallback if needed), initialize UI Automation for the current
    worker thread, and restore cursor and flyout state on exit.
    """
    with auto.UIAutomationInitializerInThread():
        orig_x, orig_y = auto.GetCursorPos()
        pre_open_handles: set[int] | None = None
        try:
            if not action_center_only:
                toast = _wait_for_toast(title, timeout=_BANNER_TIMEOUT)
                if toast is not None:
                    yield toast
                    return

            pre_open_handles = _visible_flyout_handles()
            auto.SendKeys(_ACTION_CENTER_HOTKEY, waitTime=0.5)
            toast = _wait_for_toast(
                title,
                timeout=_ACTION_CENTER_TIMEOUT,
                action_center_only=action_center_only,
            )
            if toast is None:
                raise TimeoutError(f"Timed out waiting for Windows toast {title!r}")
            yield toast
        finally:
            with suppress(*_UIA_ERRORS):
                auto.SetCursorPos(orig_x, orig_y)
            if pre_open_handles is not None:
                _close_action_center(pre_open_handles)


def _find_do_not_disturb_button() -> auto.Control | None:
    @retry(
        stop=stop_after_delay(_ACTION_CENTER_TIMEOUT),
        wait=wait_fixed(0.1),
        retry=(
            retry_if_exception_type(_UIA_ERRORS)
            | retry_if_result(lambda res: res is None)
        ),
        retry_error_callback=lambda _: None,
    )
    def _poll() -> auto.Control | None:
        for win in auto.GetRootControl().GetChildren():
            if win.ClassName not in _FLYOUT_WINDOW_CLASSES or win.IsOffscreen:
                continue
            dnd = win.Control(
                searchDepth=_TOAST_SEARCH_DEPTH,
                Compare=lambda ctrl, _: (
                    ctrl.AutomationId == "DoNotDisturbButton"
                    or (
                        ctrl.ControlType
                        in (
                            auto.ControlType.ButtonControl,
                            auto.ControlType.CheckBoxControl,
                        )
                        and "do not disturb" in (ctrl.Name or "").lower()
                    )
                ),
            )
            if dnd.Exists(maxSearchSeconds=0, searchIntervalSeconds=0):
                return dnd
        return None

    return _poll()


def disable_do_not_disturb() -> None:
    """Ensure Windows 11+ Do Not Disturb is off so toast banners are not suppressed."""
    if sys.platform != "win32" or sys.getwindowsversion().build < 22000:
        return

    from winrt.windows.ui.notifications import (
        ToastNotificationManager,
        ToastNotificationMode,
    )

    def _is_unrestricted() -> bool:
        with suppress(AttributeError, OSError):
            manager = ToastNotificationManager.get_default()
            if manager is not None:
                return bool(
                    manager.notification_mode == ToastNotificationMode.UNRESTRICTED
                )
        return True

    if _is_unrestricted():
        return

    def _toggle_off() -> None:
        with auto.UIAutomationInitializerInThread():
            orig_x, orig_y = auto.GetCursorPos()
            pre_open_handles = _visible_flyout_handles()
            auto.SendKeys(_ACTION_CENTER_HOTKEY, waitTime=0.5)
            try:
                dnd = _find_do_not_disturb_button()
                if dnd is None:
                    return
                toggle = dnd.GetPattern(auto.PatternId.TogglePattern)
                if toggle is not None and toggle.ToggleState == auto.ToggleState.On:
                    toggle.Toggle(waitTime=0.2)
                elif toggle is None and _is_visible(dnd):
                    dnd.Click(simulateMove=True, waitTime=0.2)
            finally:
                with suppress(*_UIA_ERRORS):
                    auto.SetCursorPos(orig_x, orig_y)
                _close_action_center(pre_open_handles)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(_toggle_off).result()


async def simulate_clicked(notifier: DesktopNotifier, identifier: str) -> None:
    notification = _get_notification(notifier, identifier)

    def _click_toast() -> None:
        with _with_toast(notification.title) as toast:
            toast.click_body()

    await asyncio.to_thread(_click_toast)


async def simulate_dismissed(notifier: DesktopNotifier, identifier: str) -> None:
    notification = _get_notification(notifier, identifier)

    def _dismiss(*, action_center_only: bool = False) -> None:
        with _with_toast(
            notification.title, action_center_only=action_center_only
        ) as toast:
            toast.dismiss()

    # Clicking X on a popup banner moves the toast into Notification / Action Center
    # instead of clearing it from history (and on headless Server 2022 banners may
    # ignore synthetic hover-dismiss). Dismiss the banner best-effort, then check
    # history on the main asyncio thread (WinRT ToastNotificationManagerForUser is STA
    # thread-affine) and clear it from Notification / Action Center if still present.
    with suppress(TimeoutError):
        await asyncio.to_thread(_dismiss)

    @retry(
        stop=stop_after_delay(0.5),
        wait=wait_fixed(0.05),
        retry=retry_if_result(lambda in_history: in_history),
        retry_error_callback=lambda _: True,
    )
    async def _still_in_history() -> bool:
        return identifier in await notifier.get_current_notifications()

    if await _still_in_history():
        await asyncio.to_thread(_dismiss, action_center_only=True)


async def simulate_button_pressed(
    notifier: DesktopNotifier, identifier: str, button_identifier: str
) -> None:
    notification = _get_notification(notifier, identifier)
    button_title = notification.buttons_dict[button_identifier].title

    def _press() -> None:
        with _with_toast(notification.title) as toast:
            toast.click_button(button_title)

    await asyncio.to_thread(_press)


async def simulate_replied(
    notifier: DesktopNotifier, identifier: str, reply: str
) -> None:
    notification = _get_notification(notifier, identifier)
    assert notification.reply_field is not None
    reply_button_title = notification.reply_field.button_title

    def _reply() -> None:
        with _with_toast(notification.title) as toast:
            toast.fill_reply(reply)
            toast.click_button(reply_button_title)

    await asyncio.to_thread(_reply)
