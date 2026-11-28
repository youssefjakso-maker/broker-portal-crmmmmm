"""Compatibility shim (v20): the implementation moved to portal.ai.

`import portal_ai` keeps working unchanged.
"""
from portal.ai import *  # noqa: F401,F403
from portal.ai import (
    followup_message,
    lead_seriousness_score,
    match_message,
)
