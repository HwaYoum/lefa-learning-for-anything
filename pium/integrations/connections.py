import asyncio
import json
import os
import sys
from datetime import timedelta
from time import monotonic
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

from .providers import ProviderError, request_json, secret

CALENDAR_MCP_URL = "https://calendarmcp.googleapis.com/mcp/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDAR_SCOPES = " ".join([
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.events",
])


class ToolRejected(RuntimeError):
    pass


def tool_value(result):
    if result.isError:
        raise ToolRejected("MCP 서버가 도구 호출을 거절했습니다.")
    if result.structuredContent is not None:
        return result.structuredContent
    text = "\n".join(part.text for part in result.content if isinstance(part, TextContent))
    if not text:
        raise RuntimeError("MCP 응답이 비어 있습니다.")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}


class SQLiteMCP:
    def __init__(self, database):
        self.database = Path(database).resolve()

    def call(self, name, **arguments):
        return asyncio.run(self._call(name, arguments))

    async def _call(self, name, arguments):
        env = {
            key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP")
            if key in os.environ
        }
        env.update(PIUM_MCP_DB=str(self.database), PYTHONIOENCODING="utf-8")
        params = StdioServerParameters(command=sys.executable, args=["-m", "pium.integrations.sqlite_mcp"], env=env)
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=20)) as session:
                await session.initialize()
                result = await session.call_tool(name, arguments)
        return tool_value(result)


class CalendarMCP:
    def __init__(self, data_dir, *, endpoint=CALENDAR_MCP_URL, calendar_id="primary", token=None):
        self.token_file = Path(data_dir) / "calendar-oauth.json"
        self.endpoint = endpoint
        self.calendar_id = calendar_id
        self.access_token = token
        self._cached_access = ("", 0.0)

    def credentials(self):
        client_id = secret("PIUM_CALENDAR_CLIENT_ID")
        client_secret = secret("PIUM_CALENDAR_CLIENT_SECRET")
        if not client_id or not client_secret:
            raise ProviderError("Google Calendar MCP", "Desktop OAuth Client ID와 Secret을 .env에 입력하세요.")
        return client_id, client_secret

    def access(self):
        if self.access_token:
            return self.access_token
        supplied = secret("PIUM_CALENDAR_ACCESS_TOKEN")
        if supplied:
            return supplied
        token, expiry = self._cached_access
        if token and monotonic() < expiry:
            return token
        client_id, client_secret = self.credentials()
        refresh_token = secret("PIUM_CALENDAR_REFRESH_TOKEN")
        if not refresh_token and self.token_file.is_file():
            refresh_token = json.loads(self.token_file.read_text(encoding="utf-8")).get("refresh_token")
        if not refresh_token:
            raise ProviderError("Google Calendar MCP", "uv run python -m pium calendar-auth를 실행하세요.")
        result = request_json("Google Calendar OAuth", "POST", TOKEN_URL, data={
            "client_id": client_id, "client_secret": client_secret,
            "refresh_token": refresh_token, "grant_type": "refresh_token",
        })
        token = result["access_token"]
        self._cached_access = (token, monotonic() + max(60, int(result.get("expires_in", 3600)) - 60))
        return token

    @asynccontextmanager
    async def _session(self, token):
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(headers=headers, timeout=30) as client:
            async with streamable_http_client(self.endpoint, http_client=client) as (reader, writer, _):
                async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=35)) as session:
                    await session.initialize()
                    yield session

    async def _list(self, token):
        async with self._session(token) as session:
            result = await session.list_tools()
            return [tool.name for tool in result.tools]

    async def _call(self, token, name, arguments):
        async with self._session(token) as session:
            response = await session.call_tool(name, arguments)
        return tool_value(response)

    def check(self):
        token = self.access()
        return asyncio.run(self._list(token))

    def create(self, event):
        token = self.access()
        arguments = {
            "calendarId": event["calendar_id"], "summary": event["summary"], "description": event["description"],
            "startTime": event["start"], "endTime": event["end"], "timeZone": event["time_zone"],
        }
        result = asyncio.run(self._call(token, "create_event", arguments))
        if not confirmed_event(result):
            raise RuntimeError("Google Calendar MCP 응답에서 생성된 일정 ID를 확인할 수 없습니다.")
        return result

    def find(self, event):
        token = self.access()
        result = asyncio.run(self._call(token, "list_events", {
            "calendarId": event["calendar_id"], "fullText": event["marker"],
            "startTime": event["start"], "endTime": event["end"], "timeZone": event["time_zone"],
        }))
        return find_marker(result, event["marker"])


def confirmed_event(value):
    if isinstance(value, dict):
        return bool(value.get("id")) or any(confirmed_event(value.get(key)) for key in ("event", "result", "data"))
    return False


def find_marker(value, marker):
    if isinstance(value, dict):
        if value.get("id") and marker in str(value.get("description", "")):
            return value
        for item in value.values():
            found = find_marker(item, marker)
            if found:
                return found
    if isinstance(value, list):
        for item in value:
            found = find_marker(item, marker)
            if found:
                return found
    return None
