"""Compatibility shim (v20): the implementation moved to portal.notifications.

`import portal_notifications` and
`from portal_notifications import generate_followup_notifications`
keep working unchanged.
"""
from portal.notifications import *  # noqa: F401,F403
from portal.notifications import CAIRO_TZ, generate_followup_notifications
