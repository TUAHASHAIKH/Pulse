from flask import Blueprint, redirect, render_template, request, url_for
from flask_login import login_user

from app.users import check_credentials

bp = Blueprint("login", __name__)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")
    user = check_credentials(request.form["email"], request.form["password"])
    if user is None:
        return render_template("login.html", error="Wrong email or password"), 401
    login_user(user)
    return redirect(request.args.get("next") or url_for("dashboard.home"))
