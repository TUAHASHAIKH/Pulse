from models import Order, OrderItem


def order_summaries(customer_id):
    orders = Order.objects.filter(customer_id=customer_id)
    summaries = []
    for o in orders:
        items = OrderItem.objects.filter(order_id=o.id)
        summaries.append({"id": o.id, "total": o.total, "item_count": items.count()})
    return summaries
