import re

from flask import Flask, g, redirect, render_template, request, url_for

from . import cat, filters, logs, reminders
from .auth import ANON_CSRF_COOKIE, SESSION_COOKIE, load_session
from .config import IS_PROD, config
from .security import csrf_matches, random_token
from .tenancy import ROLE_LABELS, at_least, is_platform, resolve_company


WALK_POST = re.compile(r"^/pti/[A-Za-z0-9_-]+/walk/(start|check|frame|voice|video|finish)$")


def anon_csrf():
    token = request.cookies.get(ANON_CSRF_COOKIE)
    if not token or len(token) < 20:
        token = getattr(g, "new_anon_csrf", None) or random_token(24)
        g.new_anon_csrf = token
    return token


def create_app():
    logs.setup("web")
    app = Flask(__name__, static_folder="static", static_url_path="/static")
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 31536000
    app.secret_key = config.SECRET_KEY
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=IS_PROD,
        MAX_CONTENT_LENGTH=300 * 1024 * 1024,
    )
    filters.register(app)

    @app.before_request
    def load_context():
        g.session = load_session(request.cookies.get(SESSION_COOKIE))
        g.company = None
        g.companies = []
        g.role = None
        if g.session:
            resolve_company()
        if request.method == "POST" and not WALK_POST.match(request.path):
            submitted = request.form.get("csrf")
            if g.session:
                if not csrf_matches(g.session["csrf_secret"], submitted):
                    return render_template("errors/expired.html"), 403
            else:
                cookie = request.cookies.get(ANON_CSRF_COOKIE)
                if not cookie or not submitted or cookie != submitted:
                    return render_template("errors/expired.html"), 403

    @app.after_request
    def finish(response):
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        if getattr(g, "google_map", False):
            # Google's documented allowlist for the Maps JavaScript API, on the work-order pages only.
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self' https://*.googleapis.com https://*.gstatic.com https://*.google.com; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com; "
                "img-src 'self' data: blob: https://*.googleapis.com https://*.gstatic.com https://*.google.com "
                "https://*.ggpht.com https://*.googleusercontent.com "
                "https://tile.openstreetmap.org https://*.tile.openstreetmap.org https://server.arcgisonline.com https://opengeo.ncep.noaa.gov https://api.tomtom.com; "
                "connect-src 'self' https://*.googleapis.com https://*.google.com https://*.gstatic.com; "
                "frame-src https://*.google.com; worker-src blob:; "
                "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
            )
        elif getattr(g, "hcaptcha", False):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self' https://hcaptcha.com https://*.hcaptcha.com; "
                "style-src 'self' https://hcaptcha.com https://*.hcaptcha.com; "
                "frame-src https://hcaptcha.com https://*.hcaptcha.com; "
                "connect-src 'self' https://hcaptcha.com https://*.hcaptcha.com; "
                "img-src 'self' data:; "
                "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
            )
        else:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "img-src 'self' data: blob: https://tile.openstreetmap.org https://*.tile.openstreetmap.org "
                "https://server.arcgisonline.com https://opengeo.ncep.noaa.gov https://api.tomtom.com; "
                "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if getattr(g, "walkaround", False):
            response.headers["Permissions-Policy"] = "geolocation=(self), microphone=(self), camera=(self), payment=()"
            response.headers["Content-Security-Policy"] += "; media-src 'self' blob:; connect-src 'self'"
        else:
            response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=(), payment=()"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        if IS_PROD:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        new_token = getattr(g, "new_anon_csrf", None)
        if new_token:
            response.set_cookie(
                ANON_CSRF_COOKIE, new_token, max_age=3600, httponly=True,
                samesite="Lax", secure=IS_PROD, path="/",
            )
        return response

    def reminder_panel(entity, entity_id):
        company = getattr(g, "company", None)
        if not company:
            return {"rows": [], "default": None, "zone": ""}
        items = reminders.for_entity(company["id"], entity, entity_id)
        for item in items:
            item["local"] = reminders.local(item["remind_at"], company)
        return {"rows": items, "default": reminders.default_when(company),
                "zone": company.get("timezone") or config.TIMEZONE}

    @app.context_processor
    def context():
        return {
            "session": getattr(g, "session", None),
            "company": getattr(g, "company", None),
            "companies": getattr(g, "companies", []),
            "role": getattr(g, "role", None),
            "is_platform": is_platform(),
            "role_labels": ROLE_LABELS,
            "at_least": at_least,
            "anon_csrf": anon_csrf,
            "app_config": config,
            "reminder_panel": reminder_panel,
            "cat_version": cat.VERSION,
            "audiences": reminders.AUDIENCES,
        }

    from .views.auth import bp as auth_bp
    from .views.breakdowns import bp as breakdowns_bp
    from .views.company import bp as company_bp
    from .views.dashboard import bp as dashboard_bp
    from .views.drivers import bp as drivers_bp
    from .views.faults import bp as faults_bp
    from .views.fuel import bp as fuel_bp
    from .views.trips import bp as trips_bp
    from .views.learn import bp as learn_bp
    from .views.integrations import bp as integrations_bp
    from .views.maintenance import bp as maintenance_bp
    from .views.platform import bp as platform_bp
    from .views.reminders import bp as reminders_bp
    from .views.assistant import bp as assistant_bp
    from .views.reports import bp as reports_bp
    from .views.trucks import bp as trucks_bp
    from .views.pti import bp as pti_bp
    from .views.cat import bp as cat_bp
    from .views.settings import bp as settings_bp
    from .views.billing import bp as billing_bp
    from .views.site import bp as site_bp
    from .views.alerts import bp as alerts_bp
    from .views.documents import bp as documents_bp
    from .views.trailers import bp as trailers_bp
    from .views.search import bp as search_bp
    from .views.maps import bp as maps_bp

    for blueprint in (auth_bp, dashboard_bp, trucks_bp, drivers_bp, fuel_bp, trips_bp, learn_bp,
                      maintenance_bp, breakdowns_bp, faults_bp, integrations_bp,
                      company_bp, platform_bp, reminders_bp, assistant_bp, reports_bp, pti_bp, settings_bp, cat_bp, billing_bp, site_bp, alerts_bp, documents_bp, trailers_bp, search_bp, maps_bp):
        app.register_blueprint(blueprint)

    @app.errorhandler(404)
    def not_found(err):
        return render_template("errors/404.html"), 404

    @app.errorhandler(500)
    def server_error(err):
        return render_template("errors/500.html"), 500

    return app
