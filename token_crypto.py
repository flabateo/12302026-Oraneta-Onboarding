import os

from dotenv import load_dotenv
from cryptography.fernet import Fernet

load_dotenv()

TOKEN_ENCRYPTION_KEY = os.environ["TOKEN_ENCRYPTION_KEY"]

cipher = Fernet(TOKEN_ENCRYPTION_KEY.encode("utf-8"))


def encrypt_token(token: str) -> str:
    if not token or not token.strip():
        raise ValueError("Token inválido")

    return cipher.encrypt(
        token.encode("utf-8")
    ).decode("utf-8")


def decrypt_token(encrypted_token: str) -> str:
    return cipher.decrypt(
        encrypted_token.encode("utf-8")
    ).decode("utf-8")