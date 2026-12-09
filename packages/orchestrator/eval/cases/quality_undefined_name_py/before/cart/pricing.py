def subtotal(items):
    total = 0
    for item in items:
        total += item["price"] * item["qty"]
    return total
