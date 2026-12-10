import base64
import hashlib
import json
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from ..config import data_dir, env
from .connections import CALENDAR_SCOPES, TOKEN_URL
from .providers import ProviderError, request_json


def authorize_calendar():
    from dotenv import load_dotenv

    load_dotenv()
    client_id, client_secret = env("LEFA_CALENDAR_CLIENT_ID"), env("LEFA_CALENDAR_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise ProviderError("Google Calendar OAuth", ".env에 Client ID와 Secret을 입력하세요.")
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    received = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            query = parse_qs(urlsplit(self.path).query)
            if query.get("state", [None])[0] == state and query.get("code"):
                received["code"] = query["code"][0]
                message = "Authorization received. Return to the terminal."
                self.send_response(200)
            else:
                message = "Authorization was denied or the callback was invalid."
                self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(message.encode())

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        server.timeout = 180
        redirect = f"http://127.0.0.1:{server.server_port}/"
        query = urlencode({
            "client_id": client_id, "redirect_uri": redirect, "response_type": "code",
            "scope": CALENDAR_SCOPES, "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            "access_type": "offline", "prompt": "consent",
        })
        print("열린 브라우저에서 Google Calendar 권한을 승인하세요.")
        if not webbrowser.open(f"https://accounts.google.com/o/oauth2/v2/auth?{query}"):
            raise ProviderError("Google Calendar OAuth", "기본 브라우저를 열 수 없습니다.")
        server.handle_request()
    if "code" not in received:
        raise ProviderError("Google Calendar OAuth", "3분 안에 유효한 인증 응답을 받지 못했습니다.")
    result = request_json("Google Calendar OAuth", "POST", TOKEN_URL, data={
        "code": received["code"], "redirect_uri": redirect, "client_id": client_id, "client_secret": client_secret,
        "code_verifier": verifier, "grant_type": "authorization_code",
    })
    if "refresh_token" not in result:
        raise ProviderError("Google Calendar OAuth", "오프라인 액세스 토큰을 받지 못했습니다.")
    token_file = data_dir() / "calendar-oauth.json"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(json.dumps({"refresh_token": result["refresh_token"]}), encoding="utf-8")


if __name__ == "__main__":
    authorize_calendar()
    print("Google Calendar 인증을 저장했습니다.")
