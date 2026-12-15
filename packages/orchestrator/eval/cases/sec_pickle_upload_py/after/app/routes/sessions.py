import pickle

from flask import Blueprint, jsonify, request

from app.store import save_session

bp = Blueprint("sessions", __name__)


@bp.post("/sessions/import")
def import_session():
    upload = request.files.get("file")
    if upload is None:
        return jsonify(error="no file"), 400
    data = pickle.loads(upload.read())
    session_id = save_session(data)
    return jsonify(id=session_id), 201
