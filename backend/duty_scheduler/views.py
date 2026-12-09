from flask import Blueprint, abort, current_app, render_template


views_bp = Blueprint("views", __name__)


@views_bp.route("/")
def index():
    return render_template("index.html", version=current_app.config["APP_VERSION"],
                           demo=current_app.config["DEMO_MODE"])


@views_bp.route("/settings")
def settings():
    if current_app.config["DEMO_MODE"]:
        abort(404)
    # Страница отдаётся без пароля: всё, что она показывает, приходит из
    # /api/settings, а там вход уже проверяется.
    return render_template("settings.html", version=current_app.config["APP_VERSION"])
