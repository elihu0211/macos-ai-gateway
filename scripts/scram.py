"""從 stdin 讀密碼，印出 PostgreSQL 的 SCRAM-SHA-256 verifier（RFC 5802、RFC 7677）。"""
import base64
import hashlib
import hmac
import secrets
import sys

ITERATIONS = 4096  # PostgreSQL 的 scram_iterations 預設值


def verifier(password: str, salt: bytes) -> str:
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    client_key = hmac.digest(salted, b"Client Key", "sha256")
    server_key = hmac.digest(salted, b"Server Key", "sha256")
    b64 = lambda raw: base64.b64encode(raw).decode()
    return f"SCRAM-SHA-256${ITERATIONS}:{b64(salt)}${b64(hashlib.sha256(client_key).digest())}:{b64(server_key)}"


if __name__ == "__main__":
    print(verifier(sys.stdin.read(), secrets.token_bytes(16)))
