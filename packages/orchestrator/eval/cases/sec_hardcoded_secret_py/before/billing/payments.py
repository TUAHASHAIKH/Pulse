import os

import stripe


def charge(amount_cents, token):
    stripe.api_key = os.environ["STRIPE_SECRET_KEY"]
    return stripe.Charge.create(amount=amount_cents, currency="usd", source=token)
