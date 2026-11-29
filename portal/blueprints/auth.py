"""Broker Portal v20 — auth blueprint: index, login/logout, password, language."""
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ..auth import VALID_ROLES, load_session_user, log_audit, login_required
from ..core import DEFAULT_PASSWORDS, _feature_enabled, login_failed, login_locked, login_succeeded
from ..db import db
from ..utils import clean

bp = Blueprint("auth", __name__)

@bp.route("/")
def index():
    if not load_session_user():
        if session.get("user_id"):
            session.clear()
        return redirect(url_for("login"))
    return redirect(url_for("projects"))


@bp.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        email = clean(request.form.get("email")).lower()
        password = request.form.get("password","")
        if login_locked(email):
            flash("Too many failed attempts. Try again in 15 minutes.", "error")
            return render_template("login.html"), 429
        conn=db()
        user=conn.execute("SELECT * FROM users WHERE lower(email)=? AND active=1",(email,)).fetchone()
        conn.close()
        if user and user["role"] in VALID_ROLES and check_password_hash(user["password_hash"],password):
            login_succeeded(email)
            session.clear()
            session.permanent=True
            session["user_id"]=user["id"]; session["role"]=user["role"]; session["email"]=user["email"]
            return redirect(url_for("dashboard"))
        login_failed(email)
        flash("Invalid email or password.", "error")
    return render_template("login.html")


@bp.route("/account/password", methods=["GET", "POST"])
@login_required()
def change_password():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        conn = db()
        user = conn.execute("SELECT password_hash FROM users WHERE id=?", (session["user_id"],)).fetchone()
        if not user or not check_password_hash(user["password_hash"], current):
            flash("Current password is incorrect.", "error")
        elif len(new_password) < 10:
            flash("Choose a password with at least 10 characters.", "error")
        elif new_password != confirm:
            flash("The new passwords do not match.", "error")
        elif new_password == current or new_password in DEFAULT_PASSWORDS.values():
            flash("Choose a different password from the current/default one.", "error")
        else:
            conn.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?", (generate_password_hash(new_password), session["user_id"]))
            log_audit(conn, "Changed own password", "user", session["user_id"])
            conn.commit()
            flash("Your password has been updated.", "success")
        conn.close()
    return render_template("change_password.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@bp.route("/lang/<lang>")
@login_required()
def set_language(lang):
    if not _feature_enabled("i18n"):
        abort(404)
    if lang in ("ar", "en"):
        session["lang"] = lang
    return redirect(request.referrer or url_for("dashboard"))
