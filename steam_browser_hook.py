"""Best-effort bridge for Steam UI context menus in the current Vite client.

Steam's game-action menu is a lexical component in the Steam UI bundle, so it is
not discoverable through Decky's module finder. This hook uses the same local
CEF debugger endpoint as CSS Loader to install a small, idempotent page hook.
"""

import asyncio
import json

import aiohttp

import decky  # type: ignore


CHANNEL_NAME = "steamgriddb-context-menu"
STEAM_CDP_ENDPOINT = "http://127.0.0.1:8080/json/list"
POLL_INTERVAL = 3


def describe_cdp_error(error, timeout_context):
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return f"{type(error).__name__}: {timeout_context} timed out"
    details = str(error).strip()
    return f"{type(error).__name__}: {details or 'no additional details'}"


PAGE_HOOK = r'''(() => {
  if (location.hostname !== "steamloopback.host" || window.__sgdbContextMenuHook) return;

  const channel = typeof BroadcastChannel === "function"
    ? new BroadcastChannel("steamgriddb-context-menu")
    : null;
  if (!channel) return;

  let menuLabel = "Change Artwork...";
  let activeAppId = 0;
  let frontendToken = null;
  let frontendReady = false;
  let pendingNavigationAppId = 0;
  let pendingNavigationTimer = 0;
  let insertionTimer = 0;
  let menuObserver = null;
  let menuObserverTimeout = 0;
  let menuObserverCheck = 0;
  let observedMenu = null;
  let disposed = false;
  const wrappedTileProps = new Map();

  const getReactProps = (node) => {
    const key = Object.keys(node || {}).find((name) => name.startsWith("__reactProps$"));
    return key ? node[key] : null;
  };

  const getAppId = (node) => {
    for (let element = node; element; element = element.parentElement) {
      const fiberKey = Object.keys(element).find((name) => name.startsWith("__reactFiber$"));
      let fiber = fiberKey ? element[fiberKey] : null;
      for (; fiber; fiber = fiber.return) {
        const props = fiber.memoizedProps || fiber.pendingProps || {};
        const appId = props.app?.appid ?? props.overview?.appid ??
          props.appOverview?.appid ?? props.item?.appid ?? props.appid;
        if (Number.isInteger(Number(appId)) && Number(appId) > 0) return Number(appId);
      }
    }
    return 0;
  };

  const navigateToApp = (appId) => {
    if (disposed) return;
    if (frontendReady && frontendToken) {
      channel.postMessage({ type: "navigate", appId, token: frontendToken });
      return;
    }

    pendingNavigationAppId = appId;
    window.clearTimeout(pendingNavigationTimer);
    pendingNavigationTimer = window.setTimeout(() => {
      pendingNavigationAppId = 0;
      pendingNavigationTimer = 0;
    }, 5000);
    requestRegistration();
  };

  const sendPendingNavigation = () => {
    if (!pendingNavigationAppId || !frontendReady || !frontendToken) return;
    const appId = pendingNavigationAppId;
    pendingNavigationAppId = 0;
    window.clearTimeout(pendingNavigationTimer);
    pendingNavigationTimer = 0;
    channel.postMessage({ type: "navigate", appId, token: frontendToken });
  };

  const getPropertiesRow = (menu) => [...menu.querySelectorAll('[role="menuitem"]')].find((item) => {
    const text = (item.textContent || "").trim().replace(/\u2026$/, "...");
    if (text !== "Properties" && text !== "Properties..." && text !== "Properties…") return false;
    const fiberKey = Object.keys(item).find((name) => name.startsWith("__reactFiber$"));
    for (let fiber = fiberKey ? item[fiberKey] : null; fiber; fiber = fiber.return) {
      const props = fiber.memoizedProps || fiber.pendingProps || {};
      if (typeof props.onSelected === "function" && props.onSelected.toString().includes("AppProperties")) return true;
    }
    return true;
  });

  const insertArtworkRow = (menu, appId) => {
    if (!menu?.isConnected || !appId || menu.querySelector(".sgdb-change-artwork")) return false;
    const propertiesRow = getPropertiesRow(menu);
    if (!propertiesRow) return false;
    const artworkRow = propertiesRow.cloneNode(false);
    artworkRow.classList.add("sgdb-change-artwork");
    artworkRow.setAttribute("role", "menuitem");
    artworkRow.setAttribute("aria-label", menuLabel);
    artworkRow.setAttribute("tabindex", "0");
    artworkRow.textContent = menuLabel;
    const activate = (event) => {
      event.preventDefault();
      event.stopPropagation();
      navigateToApp(appId);
      // Close the Steam menu through its own Cancel row after navigation is queued.
      window.setTimeout(() => {
        const cancel = [...menu.querySelectorAll('[role="menuitem"]')].find((item) =>
          (item.textContent || "").trim() === "Cancel"
        );
        cancel?.click();
      }, 0);
    };
    artworkRow.addEventListener("click", activate);
    artworkRow.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") activate(event);
    });
    propertiesRow.before(artworkRow);
    return true;
  };

  const stopMenuObservation = () => {
    menuObserver?.disconnect();
    menuObserver = null;
    window.clearTimeout(menuObserverTimeout);
    menuObserverTimeout = 0;
    window.clearTimeout(menuObserverCheck);
    menuObserverCheck = 0;
    observedMenu = null;
  };

  const tryPatchGameActionComponent = (appId) => {
    if (disposed) return;
    activeAppId = appId;
    if (observedMenu && !document.contains(observedMenu)) {
      stopMenuObservation();
      return;
    }
    const menu = [...document.querySelectorAll('[role="menu"]')].find((candidate) =>
      [...candidate.querySelectorAll('[role="menuitem"]')].some((item) =>
        typeof getReactProps(item)?.onClick === "function"
      )
    );
    if (menu) {
      observedMenu = menu;
      insertArtworkRow(menu, appId);
    }
  };

  const watchForGameActionMenu = (appId) => {
    stopMenuObservation();
    activeAppId = appId;
    menuObserver = new MutationObserver(() => {
      if (observedMenu && !document.contains(observedMenu)) {
        stopMenuObservation();
        return;
      }
      if (menuObserverCheck) return;
      menuObserverCheck = window.setTimeout(() => {
        menuObserverCheck = 0;
        tryPatchGameActionComponent(activeAppId);
      }, 0);
    });
    if (document.documentElement) {
      menuObserver.observe(document.documentElement, { childList: true, subtree: true });
    }
    menuObserverTimeout = window.setTimeout(() => {
      if (!observedMenu?.isConnected) stopMenuObservation();
    }, 30000);
    tryPatchGameActionComponent(appId);
  };

  const isGameArtworkHandler = (handler) => {
    if (typeof handler !== "function") return false;
    const source = handler.toString();
    return source.includes("GetAssetImage") && source.includes("ChangeArtwork") &&
      source.includes("launchSource");
  };

  const onContextMenuCapture = (event) => {
    const path = typeof event.composedPath === "function"
      ? event.composedPath()
      : (() => { const nodes = []; for (let node = event.target; node; node = node.parentElement) nodes.push(node); return nodes; })();

    for (const node of path) {
      if (!(node instanceof HTMLElement)) continue;
      const props = getReactProps(node);
      const handler = props?.onContextMenu;
      if (!isGameArtworkHandler(handler)) continue;
      const appId = getAppId(node);
      if (!appId) continue;

      if (!handler.__sgdbContextMenuWrapped) {
        const wrapped = function (...args) {
          if (disposed) return handler.apply(this, args);
          activeAppId = appId;
          const result = handler.apply(this, args);
          window.clearTimeout(insertionTimer);
          insertionTimer = window.setTimeout(() => watchForGameActionMenu(appId), 0);
          return result;
        };
        wrapped.__sgdbContextMenuWrapped = true;
        const propsKey = Object.keys(node).find((name) => name.startsWith("__reactProps$"));
        if (propsKey) {
          const wrappedProps = { ...props, onContextMenu: wrapped };
          node[propsKey] = wrappedProps;
          wrappedTileProps.set(node, { propsKey, originalProps: props, wrappedProps });
        }
      }
      return;
    }
  };

  const onChannelMessage = (event) => {
    const message = event.data || {};
    if (message.type === "label" && typeof message.label === "string" && message.label.length < 100) {
      if (message.token !== frontendToken) return;
      frontendReady = true;
      menuLabel = message.label;
      window.clearTimeout(registrationTimer);
      sendPendingNavigation();
    } else if (message.type === "register" && typeof message.token === "string" && message.token.length < 100) {
      frontendToken = message.token;
      frontendReady = false;
      channel.postMessage({ type: "registered", token: frontendToken });
    } else if (message.type === "unregister" && message.token === frontendToken) {
      frontendToken = null;
      frontendReady = false;
      requestRegistration();
    }
  };

  const requestRegistration = () => {
    if (disposed || frontendReady) return;
    channel.postMessage({ type: "request-register" });
    window.clearTimeout(registrationTimer);
    registrationTimer = window.setTimeout(requestRegistration, 1000);
  };
  let registrationTimer = 0;

  channel.addEventListener("message", onChannelMessage);
  document.addEventListener("contextmenu", onContextMenuCapture, true);
  window.__sgdbContextMenuHook = {
    cleanup() {
      disposed = true;
      document.removeEventListener("contextmenu", onContextMenuCapture, true);
      channel.removeEventListener("message", onChannelMessage);
      window.clearTimeout(insertionTimer);
      window.clearTimeout(registrationTimer);
      window.clearTimeout(pendingNavigationTimer);
      stopMenuObservation();
      pendingNavigationAppId = 0;
      for (const [node, patch] of wrappedTileProps) {
        if (node[patch.propsKey] === patch.wrappedProps) node[patch.propsKey] = patch.originalProps;
      }
      wrappedTileProps.clear();
      document.querySelectorAll(".sgdb-change-artwork").forEach((row) => row.remove());
      channel.close();
      delete window.__sgdbContextMenuHook;
    },
  };
  requestRegistration();
})()'''


class CDPTab:
    def __init__(self, target_id, websocket):
        self.target_id = target_id
        self.websocket = websocket
        self.next_id = 0
        self.pending = {}
        self.reader_task = asyncio.create_task(self._read_messages())
        self.script_id = None

    async def command(self, method, params=None, timeout=5):
        self.next_id += 1
        command_id = self.next_id
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.pending[command_id] = future
        try:
            await self.websocket.send_json({"id": command_id, "method": method, "params": params or {}})
            response = await asyncio.wait_for(future, timeout=timeout)
        except BaseException:
            if not future.done():
                future.cancel()
            raise
        finally:
            self.pending.pop(command_id, None)
        if "error" in response:
            raise RuntimeError(response["error"].get("message", method))
        return response.get("result", {})

    async def _read_messages(self):
        try:
            async for message in self.websocket:
                if message.type != aiohttp.WSMsgType.TEXT:
                    continue
                data = json.loads(message.data)
                future = self.pending.get(data.get("id"))
                if future and not future.done():
                    future.set_result(data)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            decky.logger.debug(f"SteamGridDB CDP reader stopped: {error}")
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("Steam UI CDP connection closed"))

    async def install(self):
        await self.command("Page.enable")
        await self.command("Runtime.enable")
        result = await self.command("Page.addScriptToEvaluateOnNewDocument", {"source": PAGE_HOOK})
        self.script_id = result.get("identifier")
        await self.command("Runtime.evaluate", {"expression": PAGE_HOOK, "returnByValue": True})

    async def close(self):
        try:
            await self.command("Runtime.evaluate", {
                "expression": "window.__sgdbContextMenuHook?.cleanup()",
                "returnByValue": True,
            }, timeout=1)
            if self.script_id:
                await self.command("Page.removeScriptToEvaluateOnNewDocument", {"identifier": self.script_id}, timeout=1)
        except Exception:
            pass
        self.reader_task.cancel()
        try:
            await self.reader_task
        except asyncio.CancelledError:
            pass
        await self.websocket.close()


class SteamBrowserHook:
    """Poll Steam's local CEF targets and install the page hook in Steam UI."""

    def __init__(self):
        self._task = None
        self._session = None
        self._tabs = {}
        self._running = False
        self._reported_unavailable = False

    async def start(self):
        if self._task is None:
            self._running = True
            self._task = asyncio.create_task(self._monitor())

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        for tab in list(self._tabs.values()):
            await tab.close()
        self._tabs.clear()
        if self._session:
            await self._session.close()
            self._session = None

    async def _monitor(self):
        self._session = aiohttp.ClientSession()
        try:
            while self._running:
                try:
                    async with self._session.get(STEAM_CDP_ENDPOINT, timeout=3) as response:
                        targets = await response.json()
                    page_targets = {target["id"]: target for target in targets if target.get("type") == "page"}

                    steam_ui_targets = {
                        target_id: target for target_id, target in page_targets.items()
                        if target.get("title") == "Steam Big Picture Mode" or
                        "steamloopback.host" in target.get("url", "")
                    }
                    desired_targets = steam_ui_targets

                    for target_id, tab in list(self._tabs.items()):
                        if target_id not in desired_targets or tab.reader_task.done():
                            await self._tabs.pop(target_id).close()

                    for target_id, target in desired_targets.items():
                        if target_id in self._tabs:
                            continue
                        await self._attach(target)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    if not self._reported_unavailable:
                        decky.logger.info(
                            "SteamGridDB context-menu bridge waiting for Steam UI CDP "
                            f"at {STEAM_CDP_ENDPOINT}: "
                            f"{describe_cdp_error(error, 'HTTP request')}"
                        )
                        self._reported_unavailable = True
                await asyncio.sleep(POLL_INTERVAL)
        finally:
            for tab in list(self._tabs.values()):
                await tab.close()
            self._tabs.clear()
            if self._session:
                await self._session.close()
                self._session = None
            self._task = None

    async def _attach(self, target):
        websocket = None
        tab = None
        try:
            websocket = await self._session.ws_connect(target["webSocketDebuggerUrl"], heartbeat=20)
            tab = CDPTab(target["id"], websocket)
            self._tabs[target["id"]] = tab
            location = await tab.command("Runtime.evaluate", {
                "expression": "location.href",
                "returnByValue": True,
            })
            href = location.get("result", {}).get("value", "")
            if "steamloopback.host" not in href and target.get("title") != "Steam Big Picture Mode":
                await self._tabs.pop(target["id"]).close()
                return
            await tab.install()
            self._reported_unavailable = False
            decky.logger.debug(f"SteamGridDB context-menu hook installed in {target.get('title')}")
        except asyncio.CancelledError:
            tab = self._tabs.pop(target["id"], None) or tab
            if tab:
                await tab.close()
            elif websocket:
                await websocket.close()
            raise
        except Exception as error:
            tab = self._tabs.pop(target["id"], None)
            if tab:
                await tab.close()
            if not self._reported_unavailable:
                endpoint = target.get("webSocketDebuggerUrl", STEAM_CDP_ENDPOINT)
                decky.logger.info(
                    "SteamGridDB context-menu hook could not attach to Steam UI CDP "
                    f"at {endpoint}: "
                    f"{describe_cdp_error(error, 'WebSocket attachment')}"
                )
                self._reported_unavailable = True
