from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet
from jose import JWTError, jwt
from passlib.context import CryptContext

from app.core.config import settings

_fernet = Fernet(settings.FERNET_KEY.encode())

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def password_problem(password: str, username: str = "") -> str | None:
    """Why this password is not good enough for an account to keep, or None."""
    if len(password) < 10:
        return "Use at least 10 characters."
    # bcrypt only reads the first 72 bytes, so anything longer is partly ignored.
    if len(password.encode()) > 72:
        return "Use at most 72 characters."
    kinds = sum((
        any(c.islower() for c in password),
        any(c.isupper() for c in password),
        any(c.isdigit() for c in password),
        any(not c.isalnum() for c in password),
    ))
    if kinds < 3:
        return "Use at least three of: lowercase, uppercase, numbers, symbols."
    if username and username.lower() in password.lower():
        return "Do not include your username."
    return None


def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_access_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except JWTError:
        return None


def encrypt_value(plain: str) -> str:
    return _fernet.encrypt(plain.encode()).decode()


def decrypt_value(cipher: str) -> str:
    return _fernet.decrypt(cipher.encode()).decode()
