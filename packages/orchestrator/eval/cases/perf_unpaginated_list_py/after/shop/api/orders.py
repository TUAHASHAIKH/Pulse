from flask import Blueprint, jsonify

from shop.auth import admin_required
from shop.models import Order

bp = Blueprint("orders", __name__)


@bp.get("/admin/orders")
@admin_required
def list_orders():
    orders = Order.query.order_by(Order.created_at.desc()).all()
    return jsonify([o.to_dict() for o in orders])
