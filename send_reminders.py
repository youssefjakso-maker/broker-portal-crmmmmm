"""Run the follow-up reminder job once (Task 7).

No-HTTP alternative to POST /internal/reminders/run, for the office PC
or any host that can run Python. Works against whichever DATA dir the
deployment uses via BROKER_PORTAL_DATA. No token needed here: this
script is run locally, not over HTTP.
"""
import app as portal
from portal.reminders import run_reminder_job

if __name__ == "__main__":
    portal.init_db()
    print(run_reminder_job())
