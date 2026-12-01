import threading

from flask import current_app, g

from . import cat
from .logs import get

log = get("background")


def run(label, work, finished, link=None):
    app = current_app._get_current_object()
    company = getattr(g, "company", None)
    session = getattr(g, "session", None)
    user_id = session["user_id"] if session else None

    def job():
        with app.app_context():
            g.company = company
            g.session = session
            href = link
            try:
                message, href = finished(work())
            except Exception as err:
                log.exception("%s failed", label)
                message = f"{label} failed. {str(err)[:300]}"
            if user_id:
                try:
                    cat.send(user_id, message, href=href, company_id=company["id"] if company else None)
                except Exception:
                    log.exception("bell note for %s failed", label)

    threading.Thread(target=job, name=f"bg-{label}", daemon=True).start()
