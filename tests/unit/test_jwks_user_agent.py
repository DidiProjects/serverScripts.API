"""The JWKS request names the API: Cloudflare, in front of authentik, refuses urllib's default."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.auth import JWKS_USER_AGENT, TokenVerifier


def test_jwks_is_fetched_with_the_api_user_agent():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="k1", use="sig", alg="RS256")
    body = json.dumps({"keys": [jwk]}).encode()
    seen: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("User-Agent"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        issuer = f"http://127.0.0.1:{server.server_port}/application/o/trem/"
        verifier = TokenVerifier(issuer, "trem", "serverscripts:admin")
        token = jwt.encode({"sub": "x"}, key, algorithm="RS256", headers={"kid": "k1"})
        assert verifier._key_for(token) is not None
    finally:
        server.shutdown()

    assert seen == [JWKS_USER_AGENT]
