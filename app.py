import os
from flask import Flask, request, jsonify
from nacl.signing import VerifyKey
from nacl.exceptions import BadSignatureError

app = Flask(__name__)
PUBLIC_KEY = os.environ.get("8d970dcc550b583936eca22cdcdd45ec68d2ab1c762541c6a48610257c43c5f7", "")

def verify_signature(req):
    sig = req.headers.get("X-Signature-Ed25519", "")
    ts = req.headers.get("X-Signature-Timestamp", "")
    verify_key = VerifyKey(bytes.fromhex(PUBLIC_KEY))
    verify_key.verify(ts.encode() + req.data, bytes.fromhex(sig))

@app.get("/")
def health():
    return "ok", 200

@app.post("/interactions")
def interactions():
    try:
        verify_signature(request)
    except (BadSignatureError, Exception):
        return "Invalid request signature", 401

    payload = request.get_json(force=True)
    if payload.get("type") == 1:
        return jsonify({"type": 1})

    if payload.get("type") == 2 and payload.get("data", {}).get("name") == "ping":
        return jsonify({"type": 4, "data": {"content": "pong"}})

    return jsonify({"type": 4, "data": {"content": "Comando no reconocido"}})
