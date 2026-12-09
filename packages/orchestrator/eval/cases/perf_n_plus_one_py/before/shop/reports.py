from models import Order


def order_summaries(customer_id):
    orders = Order.objects.filter(customer_id=customer_id)
    return [{"id": o.id, "total": o.total} for o in orders]
