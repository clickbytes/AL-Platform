"""Verify exact notification targeting in the disposable Android shade."""
import unittest
from unittest.mock import patch

from check_android_push import MESSAGE, tap_notification


LIST = '<node package="com.android.systemui" resource-id="com.android.systemui:id/notification_stack_scroller" bounds="[10,100][410,900]">{}</node>'
ROW = '<node package="com.android.systemui" resource-id="com.android.systemui:id/expandableNotificationRow">{}</node>'
CONTROL = '<node resource-id="android:id/expand_button" content-desc="Expand" clickable="true" bounds="[30,110][60,140]"/>'
EXACT = '<node text="' + MESSAGE + '" bounds="[30,100][220,160]"/>'


class Guest:
    def __init__(self, panels):
        self.panels = iter(panels)
        self.actions = []

    def adb(self, *args):
        return "<hierarchy>" + next(self.panels) + "</hierarchy>"

    def shell(self, *args):
        self.actions.append(args)

    def tap(self, node):
        self.actions.append(("tap", node.get("text") or node.get("content-desc")))


class ShadeTests(unittest.TestCase):
    @patch("check_android_push.time.sleep", return_value=None)
    def test_scopes_to_shade_scrolls_and_expands_only_identified_lab_row(self, _sleep):
        unrelated = ROW.format('<node text="Calendar"/>' + CONTROL)
        collapsed = ROW.format('<node text="ntfy"/>' + CONTROL)
        outside = '<node package="io.heckel.ntfy" text="' + MESSAGE + '"/>'
        offscreen = ROW.format('<node text="ntfy"/>' + CONTROL.replace("[30,110][60,140]", "[2,2][5,5]"))
        guest = Guest([outside + LIST.format(unrelated + offscreen), LIST.format(collapsed),
                       LIST.format(ROW.format('<node text="Project update"/>' + EXACT))])
        tap_notification(guest, MESSAGE, ["private-project"], None)
        self.assertIn(("input", "swipe", "210", "740", "210", "260", "450"), guest.actions)
        self.assertEqual([("tap", "Expand"), ("tap", MESSAGE)], [a for a in guest.actions if a[0] == "tap"])

    def test_duplicate_or_sensitive_shade_is_refused_before_any_tap(self):
        for content in [EXACT + EXACT, EXACT + '<node content-desc="private-project"/>']:
            with self.subTest(content=content):
                guest = Guest([LIST.format(ROW.format('<node text="Project update"/>' + content))])
                with self.assertRaises(RuntimeError):
                    tap_notification(guest, MESSAGE, ["private-project"], None)
                self.assertFalse(any(action[0] == "tap" for action in guest.actions))
                self.assertEqual(guest.actions[-1], ("cmd", "statusbar", "collapse"))
