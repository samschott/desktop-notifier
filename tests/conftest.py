from __future__ import annotations

import asyncio
import platform
import time
from collections.abc import Callable, Mapping
from typing import AsyncGenerator, Generator

import pytest
import pytest_asyncio

from desktop_notifier import DesktopNotifier, DesktopNotifierSync

if platform.system() == "Darwin":
    from rubicon.objc.eventloop import RubiconEventLoop

    def pytest_asyncio_loop_factories(
        config: pytest.Config,
        item: pytest.Item,
    ) -> Mapping[str, Callable[[], asyncio.AbstractEventLoop]]:
        return {"rubicon": RubiconEventLoop}

elif platform.system() == "Windows":
    from .backends.winrt import disable_do_not_disturb

    @pytest.fixture(scope="session", autouse=True)
    def _configure_windows_notifications() -> None:
        disable_do_not_disturb()


@pytest_asyncio.fixture
async def notifier() -> AsyncGenerator[DesktopNotifier]:
    dn = DesktopNotifier()
    # Skip requesting authorization to avoid blocking if not granted.
    dn._did_request_authorisation = True
    await dn.clear_all()
    yield dn
    await asyncio.sleep(0.1)
    await dn.clear_all()


@pytest.fixture
def notifier_sync() -> Generator[DesktopNotifierSync]:
    dn = DesktopNotifierSync()
    # Skip requesting authorization to avoid blocking if not granted.
    dn._async_api._did_request_authorisation = True
    dn.clear_all()
    yield dn
    time.sleep(0.1)
    dn.clear_all()
