def subtotal(items):
    total = 0
    for item in items:
        total += item["price"] * item["qty"]
    return total


def subtotal_with_discount(items, discount):
    totl = subtotal(items)
    return total * (1 - discount)
