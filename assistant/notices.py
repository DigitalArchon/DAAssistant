"""Desktop notifications, handed to the notification server without waiting for it.

libnotify's show() is a D-Bus call that waits for the server's answer, on the main loop
- 25 seconds, D-Bus's own limit, when the server does not answer: a desktop still
starting, a notification daemon stuck. The app notifies from the main loop, at every
start and after most of what it does, so here the same call
(org.freedesktop.Notifications.Notify) is sent and its answer read when it comes, with
NOTIFY_SECONDS at most for it: nothing waits for it. Each notification replaces the one
before (its id, from the server's answer), as libnotify's update() did.
"""

import os

from gi.repository import Gio, GLib

BUS_NAME = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
NOTIFY_SECONDS = 5


class Notifier:
    def __init__(self, app_name, bus=None):
        self.app_name = app_name
        self._bus = bus
        self._id = 0            # the notification shown last, which the next replaces

    def show(self, message, urgency="low"):
        """Send `message`; True once it is on its way (not that it was shown), False
        where there is no session bus to send it on."""
        try:
            bus = self._bus or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            return False
        self._bus = bus
        hints = {"urgency": GLib.Variant("y", 1 if urgency == "normal" else 0),
                 "sender-pid": GLib.Variant("x", os.getpid())}

        def answered(connection, result):
            try:
                self._id = connection.call_finish(result).unpack()[0]
            except GLib.Error as e:
                print(f"[{self.app_name}] notification not shown ({e.message}): "
                      f"{message}")

        try:
            bus.call(BUS_NAME, PATH, BUS_NAME, "Notify",
                     GLib.Variant("(susssasa{sv}i)", (self.app_name, self._id, "",
                                                     self.app_name, message, [], hints,
                                                     -1)),
                     GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE,
                     NOTIFY_SECONDS * 1000, None, answered)
        except (GLib.Error, TypeError, OverflowError):
            return False
        return True


def available(timeout_ms=2000):
    """Whether a notification server is on the session bus, or can be started there -
    for --probe, which is not the main loop of the app."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        for method in ("ListNames", "ListActivatableNames"):
            names = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                  "org.freedesktop.DBus", method, None,
                                  GLib.VariantType("(as)"), Gio.DBusCallFlags.NONE,
                                  timeout_ms, None).unpack()[0]
            if BUS_NAME in names:
                return True
    except GLib.Error:
        pass
    return False
