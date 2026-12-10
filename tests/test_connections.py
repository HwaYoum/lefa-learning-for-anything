import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from src.integrations.connections import CalendarMCP


def test_calendar_accepts_legacy_credentials_and_prefers_lefa_values(tmp_path, monkeypatch):
    monkeypatch.delenv("LEFA_CALENDAR_CLIENT_ID", raising=False)
    monkeypatch.delenv("LEFA_CALENDAR_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("PIUM_CALENDAR_CLIENT_ID", "legacy-client")
    monkeypatch.setenv("PIUM_CALENDAR_CLIENT_SECRET", "legacy-secret")
    calendar = CalendarMCP(tmp_path)
    assert calendar.credentials() == ("legacy-client", "legacy-secret")

    monkeypatch.setenv("LEFA_CALENDAR_CLIENT_ID", "lefa-client")
    monkeypatch.setenv("LEFA_CALENDAR_CLIENT_SECRET", "lefa-secret")
    assert calendar.credentials() == ("lefa-client", "lefa-secret")


def test_calendar_mcp_protocol_and_approved_destination(tmp_path):
    received = []

    class CalendarStub(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(body)
            method = body["method"]
            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            if method == "initialize":
                result = {"protocolVersion": body["params"]["protocolVersion"], "capabilities": {"tools": {}},
                          "serverInfo": {"name": "calendar fixture", "version": "1"}}
            elif method == "tools/list":
                result = {"tools": [{"name": name, "inputSchema": {"type": "object"}}
                                    for name in ("create_event", "list_events")]}
            else:
                args = body["params"]["arguments"]
                if body["params"]["name"] == "list_events":
                    value = {"events": [{"id": "fixture-1", "description": args["fullText"]}]}
                else:
                    value = {"id": "fixture-1", "description": args["description"]}
                result = {"content": [], "structuredContent": value}
            raw = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), CalendarStub) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            calendar = CalendarMCP(tmp_path, endpoint=f"http://127.0.0.1:{server.server_port}/mcp",
                                   calendar_id="changed-setting", token="test-token")
            event = {"calendar_id": "approved-id", "summary": "SQL", "description": "pium-op-lesson-1",
                     "marker": "pium-op-lesson-1",
                     "start": "2032-01-02T19:00:00", "end": "2032-01-02T21:00:00", "time_zone": "Asia/Seoul"}
            assert "create_event" in calendar.check()
            assert calendar.create(event)["id"] == "fixture-1"
            assert calendar.find(event)["id"] == "fixture-1"
        finally:
            server.shutdown()
            thread.join(timeout=5)

    calls = [body["params"] for body in received if body["method"] == "tools/call"]
    assert [call["name"] for call in calls] == ["create_event", "list_events"]
    assert all(call["arguments"]["calendarId"] == "approved-id" for call in calls)
    assert calls[1]["arguments"]["fullText"] == "pium-op-lesson-1"
