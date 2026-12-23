"""What programs tell accessibility clients: a button was pressed, a box was ticked, a text or a name changed.

One thread, in COM's multithreaded apartment (in any other the calls would wait for a message loop), listens to the
last few windows that were acted on, and all in them. A window is asked for once: that takes about 40 ms.

An event is a reason to look, and evidence of a press; it is not a result. Some programs send none at all (measured:
Edge's pages), so nothing may depend on one coming.
"""
import collections
import logging
import queue
import threading
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

INVOKED, MENU_OPENED, SELECTED, LIVE_REGION = 20009, 20003, 20012, 20024
NAME, ENABLED, VALUE, RANGE, EXPAND, SELECTION, TOGGLE = 30005, 30010, 30045, 30047, 30070, 30079, 30086
_EVENTS = (INVOKED, MENU_OPENED, SELECTED, LIVE_REGION)
_PROPERTIES = (NAME, ENABLED, VALUE, RANGE, EXPAND, SELECTION, TOGGLE)
SUBTREE = 7
WINDOWS = 6             # listened to at once


@dataclass(frozen=True)
class Event:
    at: float               # time.perf_counter()
    kind: str               # "event" or "property"
    what: int               # which one
    element: tuple          # its runtime id
    type: int               # its control type
    name: str
    value: object = None    # a property's new value
    window: int = 0         # the listened window it is in


class Listener:
    def __init__(self):
        self.seen = collections.deque(maxlen=2000)
        self._asked, self._ready = queue.Queue(), {}        # windows to begin with; {window: set once it is listened to}
        self._thread = None
        self._lock = threading.Lock()

    def listen(self, hwnd, timeout=0.06):
        """Listen to a window. Gives whether it does by now: a program that is slow to answer is not waited for."""
        with self._lock:
            ready = self._ready.get(hwnd)
            if ready is None:
                if len(self._ready) >= WINDOWS:
                    self._ready = {}
                    self._asked.put(None)
                ready = self._ready[hwnd] = threading.Event()
                self._asked.put(hwnd)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="autocua-events", daemon=True)
                self._thread.start()
        return ready.wait(timeout)

    def stop(self):
        with self._lock:
            if self._ready:
                self._ready = {}
                self._asked.put(None)

    def since(self, moment):
        return [e for e in list(self.seen) if e.at >= moment]

    def _run(self):
        import comtypes
        import comtypes.client

        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        api = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=api.IUIAutomation)
        seen = self.seen

        def note(window, kind, what, sender, value=None):
            try:
                seen.append(Event(time.perf_counter(), kind, what, tuple(sender.GetCachedPropertyValue(30000)),
                                  sender.CachedControlType, sender.CachedName or "", value, window))
            except Exception:           # it went as it told
                pass
            return 0

        class Heard(comtypes.COMObject):
            _com_interfaces_ = [api.IUIAutomationEventHandler, api.IUIAutomationPropertyChangedEventHandler]
            window = 0

            def IUIAutomationEventHandler_HandleAutomationEvent(self, this, sender, event):
                return note(self.window, "event", event, sender)

            def IUIAutomationPropertyChangedEventHandler_HandlePropertyChangedEvent(self, this, sender, prop, value):
                try:
                    value = value.value
                except Exception:
                    value = None
                return note(self.window, "property", prop, sender, value)

        cache = uia.CreateCacheRequest()
        for prop in (30000, 30003, NAME):
            cache.AddProperty(prop)
        while True:
            hwnd = self._asked.get()
            try:
                if hwnd is None:
                    uia.RemoveAllEventHandlers()
                    continue
                window, heard = uia.ElementFromHandle(hwnd), Heard()
                heard.window = hwnd
                for event in _EVENTS:
                    uia.AddAutomationEventHandler(event, window, SUBTREE, cache, heard)
                uia.AddPropertyChangedEventHandler(window, SUBTREE, cache, heard, list(_PROPERTIES))
                ready = self._ready.get(hwnd)
                if ready is not None:
                    ready.set()
            except Exception as e:              # it closed, or does not answer: seen without events then
                logger.info("events: window %s is not listened to: %r", hwnd, e)


listener = Listener()
