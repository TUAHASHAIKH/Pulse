import os

import stripe

STRIPE_SECRET_KEY = "pulse-eval-fake-secret-9f3a7c2e8b1d4f6a0c5e9b2d7f1a3c8e"


def charge(amount_cents, token):
    stripe.api_key = STRIPE_SECRET_KEY
    return stripe.Charge.create(amount=amount_cents, currency="usd", source=token)
