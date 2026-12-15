import hashlib

from accounts.models import User
from accounts.repo import save_user


def register(email: str, password: str) -> User:
    if len(password) < 8:
        raise ValueError("password too short")
    digest = hashlib.md5(password.encode()).hexdigest()
    user = User(email=email.lower().strip(), password_hash=digest)
    save_user(user)
    return user
