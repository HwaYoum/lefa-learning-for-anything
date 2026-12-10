"""MCP clients: the internal SQLite server (stdio) and Google Calendar's remote MCP server (HTTP)."""
import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from time import monotonic

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

from ..config import data_dir, env, progress_db, topics_dir
from .providers import ProviderError, request_json

CALENDAR_MCP_URL = "https://calendarmcp.googleapis.com/mcp/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDAR_SCOPES = " ".join([
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.events",
])


def tool_value(result):
    if result.isError:
        text = "\n".join(p.text for p in result.content if isinstance(p, TextContent))
        raise ProviderError("MCP", f"서버가 도구 호출을 거절했습니다. {text[:200]}")
    if result.structuredContent is not None:
        return result.structuredContent
    text = "\n".join(p.text for p in result.content if isinstance(p, TextContent))
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}


def internal_mcp(name, **arguments):
    """Call a tool of the project's own MCP server (src/integrations/sqlite_mcp.py) over stdio."""
    async def run():
        keep = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP")
        params = StdioServerParameters(command=sys.executable, args=["-m", "src.integrations.sqlite_mcp"], env={
            **{k: os.environ[k] for k in keep if k in os.environ},
            "LEFA_TOPICS_DIR": str(topics_dir().resolve()), "LEFA_PROGRESS_DB": str(progress_db().resolve()),
            "PYTHONIOENCODING": "utf-8",
        })
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=20)) as session:
                await session.initialize()
                return tool_value(await session.call_tool(name, arguments))
    return asyncio.run(run())


_cached = {"token": "", "expiry": 0.0}


def calendar_access_token():
    if _cached["token"] and monotonic() < _cached["expiry"]:
        return _cached["token"]
    client_id, client_secret = env("LEFA_CALENDAR_CLIENT_ID"), env("LEFA_CALENDAR_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise ProviderError("Google Calendar MCP", "Desktop OAuth Client ID와 Secret을 .env에 입력하세요.")
    refresh = env("LEFA_CALENDAR_REFRESH_TOKEN")
    token_file = data_dir() / "calendar-oauth.json"
    if not refresh and token_file.is_file():
        refresh = json.loads(token_file.read_text(encoding="utf-8")).get("refresh_token", "")
    if not refresh:
        raise ProviderError("Google Calendar MCP", "uv run python -m src.integrations.oauth 를 먼저 실행하세요.")
    result = request_json("Google Calendar OAuth", "POST", TOKEN_URL, data={
        "client_id": client_id, "client_secret": client_secret, "refresh_token": refresh,
        "grant_type": "refresh_token",
    })
    _cached.update(token=result["access_token"], expiry=monotonic() + max(60, int(result.get("expires_in", 3600)) - 60))
    return _cached["token"]


@asynccontextmanager
async def calendar_session():
    headers = {"Authorization": f"Bearer {calendar_access_token()}"}
    async with httpx.AsyncClient(headers=headers, timeout=30) as client:
        async with streamable_http_client(CALENDAR_MCP_URL, http_client=client) as (reader, writer, _):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=35)) as session:
                await session.initialize()
                yield session


def create_calendar_events(events):
    """Create each event through the external Calendar MCP `create_event` tool; return the confirmed IDs."""
    async def run():
        created = []
        async with calendar_session() as session:
            for event in events:
                value = tool_value(await session.call_tool("create_event", {
                    "calendarId": env("LEFA_CALENDAR_ID", "primary"), "summary": event["summary"],
                    "description": event["description"], "startTime": event["start"], "endTime": event["end"],
                    "timeZone": env("LEFA_TIME_ZONE", "Asia/Seoul"),
                }))
                event_id = value.get("id") or (value.get("event") or {}).get("id")
                if not event_id:
                    raise ProviderError("Google Calendar MCP", "생성된 일정 ID를 확인할 수 없습니다.")
                created.append({"summary": event["summary"], "start": event["start"], "event_id": event_id})
        return created
    return asyncio.run(run())
