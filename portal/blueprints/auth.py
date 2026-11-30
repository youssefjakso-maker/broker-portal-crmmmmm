"""Broker Portal v20 — auth blueprint: index, login/logout, password, language."""
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ..auth import VALID_ROLES, load_session_user, log_audit, login_required, validate_new_password
from ..core import _feature_enabled, login_failed, login_locked, login_succeeded, reset_failed, reset_locked
from ..db import db
from ..i18n import current_lang, t, terr
from ..mail import MailError, send_mail
from ..password_reset import consume_reset_token, create_reset_token, verify_reset_token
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
            flash(t("flash.login_locked", current_lang()), "error")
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
        flash(t("flash.login_invalid", current_lang()), "error")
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
            flash(t("flash.pwd_current_wrong", current_lang()), "error")
        elif (error := validate_new_password(new_password, current)):
            flash(terr(error, current_lang()), "error")
        elif new_password != confirm:
            flash(t("flash.pwd_mismatch", current_lang()), "error")
        else:
            conn.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?", (generate_password_hash(new_password), session["user_id"]))
            log_audit(conn, "Changed own password", "user", session["user_id"])
            conn.commit()
            flash(t("flash.pwd_updated", current_lang()), "success")
        conn.close()
    return render_template("change_password.html")


@bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = clean(request.form.get("email")).lower()
        if reset_locked(email):
            flash(t("flash.reset_locked", current_lang()), "error")
            return render_template("forgot_password.html"), 429
        # Every request counts toward the throttle, whether or not the
        # email belongs to an account, so the throttle never leaks existence.
        reset_failed(email)
        mail_failed = False
        conn = db()
        user = conn.execute("SELECT * FROM users WHERE lower(email)=? AND active=1", (email,)).fetchone()
        conn.close()
        if user:
            conn = db()
            try:
                token = create_reset_token(conn, user["id"])
            finally:
                conn.close()
            link = url_for("reset_password", token=token, _external=True)
            body = (
                "أهلاً بك،\n\n"
                "طلبت إعادة تعيين كلمة المرور الخاصة بك في Broker Portal.\n"
                "استخدم الرابط التالي لاختيار كلمة مرور جديدة (صالح لمدة 60 دقيقة):\n"
                f"{link}\n\n"
                "إذا لم تطلب إعادة التعيين، تجاهل هذه الرسالة.\n\n"
                "—\n\n"
                "Hello,\n\n"
                "You requested a password reset for your Broker Portal account.\n"
                "Use the following link to choose a new password (valid for 60 minutes):\n"
                f"{link}\n\n"
                "If you did not request this, ignore this message."
            )
            try:
                send_mail(user["email"], t("mail.reset_subject", current_lang()), body)
            except MailError as exc:
                # Q4: the mail did not go out — say so (and log it) instead
                # of claiming the link was sent. The token still exists, so
                # the user can retry once mail is configured.
                current_app.logger.warning("Password-reset mail failed for %s: %s", email, exc)
                mail_failed = True
        if mail_failed:
            flash(t("flash.reset_mail_failed", current_lang()), "error")
        else:
            # Identical response whether or not an account exists with this
            # email (anti-enumeration); only a real mail failure differs.
            flash(t("flash.reset_sent", current_lang()), "success")
    return render_template("forgot_password.html")


@bp.route("/reset-password", methods=["GET", "POST"])
def reset_password():
    token = request.args.get("token", "")
    conn = db()
    try:
        user_id = verify_reset_token(conn, token)
        if user_id is None:
            return render_template("reset_password.html", token_valid=False), 400
        if request.method == "POST":
            new_password = request.form.get("new_password", "")
            confirm = request.form.get("confirm_password", "")
            user = conn.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
            if not user:
                return render_template("reset_password.html", token_valid=False), 400
            error = validate_new_password(new_password, current_hash=user["password_hash"])
            if error:
                flash(terr(error, current_lang()), "error")
            elif new_password != confirm:
                flash(t("flash.pwd_mismatch", current_lang()), "error")
            else:
                # Consume only on a valid new password, so a rejected
                # attempt does not burn the token. consume is guarded by
                # used_at IS NULL, so a double submit can only win once.
                if consume_reset_token(conn, token) is None:
                    return render_template("reset_password.html", token_valid=False), 400
                conn.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
                             (generate_password_hash(new_password), user_id))
                log_audit(conn, "Reset password via email link", "user", user_id)
                conn.commit()
                flash(t("flash.reset_done", current_lang()), "success")
                return redirect(url_for("login"))
        return render_template("reset_password.html", token_valid=True)
    finally:
        conn.close()


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@bp.route("/lang/<lang>")
def set_language(lang):
    if not _feature_enabled("i18n"):
        abort(404)
    if lang in ("ar", "en"):
        session["lang"] = lang
    return redirect(request.referrer or url_for("dashboard"))
