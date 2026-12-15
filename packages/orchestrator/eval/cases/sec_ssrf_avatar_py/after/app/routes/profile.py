import requests
from flask import Blueprint, jsonify, request

from app.auth import login_required, current_user
from app.storage import put_image

bp = Blueprint("profile", __name__)


@bp.post("/profile/avatar")
@login_required
def set_avatar_from_url():
    url = request.json.get("url", "")
    resp = requests.get(url, timeout=10)
    if resp.status_code != 200:
        return jsonify(error="could not download image"), 400
    key = put_image(current_user().id, resp.content)
    return jsonify(avatar=key)
