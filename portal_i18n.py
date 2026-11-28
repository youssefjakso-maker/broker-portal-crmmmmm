"""Compatibility shim (v20): the implementation moved to portal.i18n.

`import portal_i18n` and `from portal_i18n import t, lang_for, direction`
keep working unchanged.
"""
from portal.i18n import *  # noqa: F401,F403
from portal.i18n import STRINGS, direction, lang_for, t
