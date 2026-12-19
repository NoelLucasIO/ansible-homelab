"""Cairn: an MCP server over a PostgreSQL ledger of per-project work state.

Claude calls it directly (no copy-paste): open a session to get the project brief, record
tasks and decisions as they happen, close the session with a handoff for next time.

Environment:
  CAIRN_DSN      libpq connection string without the password (host=... dbname=... user=...)
  CAIRN_DB_PASSWORD
  CAIRN_TOKEN    bearer token clients must send (Authorization: Bearer <token>)
  CAIRN_BIND     default 127.0.0.1
  CAIRN_PORT     default 8585
  CAIRN_ALLOWED_HOSTS  comma-separated Host headers accepted (the public name behind NPM)
"""

from __future__ import annotations

import contextlib
import hmac
import logging
import os
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, Literal

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from starlette.requests import Request
from starlette.responses import JSONResponse

log = logging.getLogger("cairn")

Status = Literal["open", "in_progress", "blocked", "done", "dropped"]
ProjectStatus = Literal["active", "paused", "done", "archived"]

INSTRUCTIONS = """\
Cairn holds the working state of Noel's projects: open tasks, decisions with their reasons,
and where each session stopped. Knowledge (how-tos, reference, write-ups) belongs in Trilium,
not here; link to the Trilium note instead of copying it.

Protocol:
1. When a conversation starts working on a known project, call cairn_open(project) once and
   treat the brief it returns as ground truth. Don't ask Noel for context that is in it.
   Keep the session number it returns and pass it as `session` to every write in this conversation.
2. As work happens, record it: cairn_add_task for genuinely new work, cairn_update_task when a
   task's status changes (in_progress, blocked with a blocker, done, dropped), cairn_add_decision
   for choices a future session needs to know, with the rationale and the alternatives rejected.
   Not every micro-step: only what someone picking this up cold would need.
3. When Noel says /close, wraps up, or the work clearly ends, call cairn_close(session,
   summary, next_step). The summary is what was actually done; next_step is the single most
   important thing to pick up next.
4. A next step or task that waits on Noel (commit, deploy, AAP run, hardware): check it against
   git and the live systems right after cairn_open, before repeating it, and record what you
   found. When writing such a handoff, name the exact check (files or commit subject, job
   template, unit or host) so the next session can confirm it.
Unknown project: cairn_projects lists them; cairn_add_project creates one when Noel asks.
Stale description, link or status (a project ended or changed shape): cairn_update_project.
"""


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise SystemExit(f"cairn: {name} is not set")
    return value


DSN = _env("CAIRN_DSN")
DB_PASSWORD = os.environ.get("CAIRN_DB_PASSWORD", "")
TOKEN = _env("CAIRN_TOKEN")
BIND = os.environ.get("CAIRN_BIND", "127.0.0.1")
PORT = int(os.environ.get("CAIRN_PORT", "8585"))
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("CAIRN_ALLOWED_HOSTS", "").split(",") if h.strip()]

if len(TOKEN) < 32:
    raise SystemExit("cairn: CAIRN_TOKEN must be at least 32 characters")

pool = AsyncConnectionPool(
    DSN,
    kwargs={"password": DB_PASSWORD, "row_factory": dict_row, "autocommit": False,
            "options": "-c search_path=cairn"} if DB_PASSWORD else
           {"row_factory": dict_row, "autocommit": False, "options": "-c search_path=cairn"},
    min_size=1,
    max_size=4,
    open=False,
)


@contextlib.asynccontextmanager
async def lifespan(_server: MCPServer) -> AsyncIterator[None]:
    await pool.open(wait=True, timeout=30)
    try:
        yield
    finally:
        await pool.close()


mcp = MCPServer(
    name="cairn",
    title="Cairn",
    description="Per-project tasks, decisions and session handoffs",
    instructions=INSTRUCTIONS,
    version="1.1.0",
    lifespan=lifespan,
)


# --- helpers ---------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def db():
    """A cursor in one transaction: committed on success, rolled back on any error. Bad input
    the database refuses (a CHECK, a missing row) goes back to Claude as a readable ToolError."""
    try:
        async with pool.connection() as conn, conn.cursor() as cur:
            yield cur
    except (psycopg.errors.IntegrityError, psycopg.errors.DataError) as exc:
        detail = exc.diag.message_primary or type(exc).__name__
        if exc.diag.constraint_name:
            detail += f" ({exc.diag.constraint_name})"
        raise ToolError(f"Refused by the database: {detail}") from exc


def _jsonable(row: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in row.items():
        if isinstance(v, datetime):
            v = v.isoformat(timespec="minutes")
        if v in ("", None, []) and k not in ("open", "blocked", "in_progress"):
            continue  # keep briefs compact
        out[k] = v
    return out


async def _project_exists(cur, project: str) -> None:
    await cur.execute("SELECT 1 FROM projects WHERE slug = %s", (project,))
    if await cur.fetchone() is None:
        await cur.execute("SELECT slug FROM projects ORDER BY slug")
        known = ", ".join(r["slug"] for r in await cur.fetchall()) or "none yet"
        raise ToolError(f"No project '{project}'. Known projects: {known}. "
                         "Use cairn_add_project to create it (only when Noel asks).")


async def _session_ok(cur, session_id: int | None, project: str | None = None) -> None:
    if session_id is None:
        return
    await cur.execute("SELECT project, closed_at FROM sessions WHERE id = %s", (session_id,))
    row = await cur.fetchone()
    if row is None:
        raise ToolError(f"No session {session_id}.")
    if project and row["project"] != project:
        raise ToolError(f"Session {session_id} belongs to project '{row['project']}', not '{project}'.")


# --- tools -----------------------------------------------------------------------------


@mcp.tool()
async def cairn_projects(include_inactive: bool = False) -> list[dict[str, Any]]:
    """List projects with their open/blocked counts and last next step."""
    async with db() as cur:
        await cur.execute(
            "SELECT v.*, p.description, p.link FROM v_project_status v JOIN projects p USING (slug)"
            + ("" if include_inactive else " WHERE v.status IN ('active', 'paused')")
            + " ORDER BY v.last_session_at DESC NULLS LAST, v.slug")
        return [_jsonable(r) for r in await cur.fetchall()]


@mcp.tool()
async def cairn_add_project(slug: str, name: str, description: str = "", link: str = "",
                            status: ProjectStatus = "active") -> dict[str, Any]:
    """Create a new project (only when Noel asks). slug: lowercase letters, digits and hyphens
    (e.g. "hcp-vm"). To change an existing project use cairn_update_project."""
    async with db() as cur:
        await cur.execute(
            """INSERT INTO projects (slug, name, description, link, status)
               VALUES (%s, %s, %s, %s, %s) ON CONFLICT (slug) DO NOTHING RETURNING *""",
            (slug, name, description, link, status))
        row = await cur.fetchone()
        if row is None:
            raise ToolError(f"Project '{slug}' already exists; use cairn_update_project to change it.")
        return _jsonable(row)


@mcp.tool()
async def cairn_update_project(project: str, name: str | None = None,
                               description: str | None = None, link: str | None = None,
                               status: ProjectStatus | None = None, note: str = "",
                               session: int | None = None) -> dict[str, Any]:
    """Change a project's name, description, link or status (paused, done, archived when it ends).
    Fields left out are unchanged. note explains why; every change is kept in the project's history."""
    sets, args = [], []
    for col, val in (("name", name), ("description", description), ("link", link),
                     ("status", status)):
        if val is not None:
            sets.append(f"{col} = %s")
            args.append(val)
    if not sets:
        raise ToolError("Nothing to change.")
    async with db() as cur:
        await _project_exists(cur, project)
        await _session_ok(cur, session, project)
        await cur.execute("SELECT set_config('cairn.note', %s, true), "
                          "set_config('cairn.session', %s, true)",
                          (note, "" if session is None else str(session)))
        await cur.execute(
            f"UPDATE projects SET {', '.join(sets)} WHERE slug = %s "
            "RETURNING slug, name, description, link, status, updated_at",
            (*args, project))
        return _jsonable(await cur.fetchone())


@mcp.tool()
async def cairn_open(project: str, client: str = "") -> dict[str, Any]:
    """Start a session on a project and return its brief: open/in-progress/blocked tasks,
    recent decisions and the last session's summary and next step. Call once per conversation;
    pass the returned session to later calls. client: where this runs (e.g. "claude.ai mobile")."""
    async with db() as cur:
        await _project_exists(cur, project)
        await cur.execute("SELECT * FROM projects WHERE slug = %s", (project,))
        proj = await cur.fetchone()
        await cur.execute(
            """SELECT id, opened_at, closed_at, summary, next_step FROM sessions
                WHERE project = %s ORDER BY opened_at DESC LIMIT 3""", (project,))
        recent = await cur.fetchall()
        await cur.execute(
            """SELECT id, title, detail, status, priority, blocker, tags, updated_at FROM tasks
                WHERE project = %s AND status IN ('open', 'in_progress', 'blocked')
                ORDER BY CASE status WHEN 'in_progress' THEN 0 WHEN 'blocked' THEN 1 ELSE 2 END,
                         priority, id""", (project,))
        tasks = await cur.fetchall()
        await cur.execute(
            """SELECT id, title, closed_at FROM tasks
                WHERE project = %s AND status = 'done' ORDER BY closed_at DESC LIMIT 5""", (project,))
        done = await cur.fetchall()
        await cur.execute(
            """SELECT id, decision, rationale, alternatives, link, created_at FROM decisions
                WHERE project = %s AND superseded_by IS NULL
                ORDER BY created_at DESC LIMIT 10""", (project,))
        decisions = await cur.fetchall()
        await cur.execute(
            "INSERT INTO sessions (project, client) VALUES (%s, %s) RETURNING id, opened_at",
            (project, client))
        session = await cur.fetchone()
    unclosed = [s["id"] for s in recent if s["closed_at"] is None]
    return {
        "session": session["id"],
        "project": _jsonable(proj),
        "last_session": _jsonable(recent[0]) if recent else None,
        "earlier_sessions": [_jsonable(s) for s in recent[1:]],
        "unclosed_sessions": unclosed,   # ended without a handoff; their summary is missing
        "tasks": [_jsonable(t) for t in tasks],
        "recently_done": [_jsonable(t) for t in done],
        "decisions": [_jsonable(d) for d in decisions],
    }


@mcp.tool()
async def cairn_add_task(project: str, title: str, detail: str = "", priority: int = 3,
                         tags: list[str] | None = None, status: Status = "open",
                         session: int | None = None) -> dict[str, Any]:
    """Record a genuinely new task. priority 1 (highest) to 5. title: short, imperative."""
    async with db() as cur:
        await _project_exists(cur, project)
        await _session_ok(cur, session, project)
        await cur.execute(
            """INSERT INTO tasks (project, title, detail, priority, tags, status, session_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id, title, status, priority""",
            (project, title, detail, priority, tags or [], status, session))
        return await cur.fetchone()


@mcp.tool()
async def cairn_update_task(task_id: int, status: Status | None = None, blocker: str | None = None,
                            detail: str | None = None, priority: int | None = None,
                            title: str | None = None, note: str = "",
                            session: int | None = None) -> dict[str, Any]:
    """Change a task. Give a blocker when setting status to blocked; note explains the change
    (kept in the task's history). Fields left out are unchanged."""
    if status == "blocked" and not blocker:
        raise ToolError("Say what blocks it: pass blocker when status is 'blocked'.")
    sets, args = [], []
    for col, val in (("status", status), ("blocker", blocker), ("detail", detail),
                     ("priority", priority), ("title", title)):
        if val is not None:
            sets.append(f"{col} = %s")
            args.append(val)
    if status is not None and status != "blocked" and blocker is None:
        sets.append("blocker = ''")
    if not sets:
        raise ToolError("Nothing to change.")
    async with db() as cur:
        await _session_ok(cur, session)
        await cur.execute("SELECT set_config('cairn.note', %s, true), "
                          "set_config('cairn.session', %s, true)",
                          (note, "" if session is None else str(session)))
        await cur.execute(
            f"UPDATE tasks SET {', '.join(sets)} WHERE id = %s "
            "RETURNING id, project, title, status, priority, blocker, closed_at",
            (*args, task_id))
        row = await cur.fetchone()
        if row is None:
            raise ToolError(f"No task {task_id}.")
        return _jsonable(row)


@mcp.tool()
async def cairn_add_decision(project: str, decision: str, rationale: str, alternatives: str = "",
                             tags: list[str] | None = None, link: str = "",
                             supersedes: int | None = None,
                             session: int | None = None) -> dict[str, Any]:
    """Record a decision a future session must know: what was chosen, why, and what was
    rejected. link: Trilium note or doc with the detail. supersedes: id of the decision it replaces."""
    async with db() as cur:
        await _project_exists(cur, project)
        await _session_ok(cur, session, project)
        await cur.execute(
            """INSERT INTO decisions (project, decision, rationale, alternatives, tags, link, session_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id, decision""",
            (project, decision, rationale, alternatives, tags or [], link, session))
        row = await cur.fetchone()
        if supersedes is not None:
            await cur.execute(
                "UPDATE decisions SET superseded_by = %s WHERE id = %s AND project = %s RETURNING id",
                (row["id"], supersedes, project))
            if await cur.fetchone() is None:
                raise ToolError(f"No decision {supersedes} in '{project}'; nothing recorded.")
        return row


@mcp.tool()
async def cairn_close(session: int, summary: str, next_step: str) -> dict[str, Any]:
    """End a session with the handoff: summary of what was actually done (3-6 sentences) and the
    single most important next step. Calling it again on a closed session replaces the handoff."""
    async with db() as cur:
        await cur.execute(
            """UPDATE sessions SET closed_at = coalesce(closed_at, now()), summary = %s, next_step = %s
                WHERE id = %s RETURNING id, project, opened_at, closed_at""",
            (summary, next_step, session))
        row = await cur.fetchone()
        if row is None:
            raise ToolError(f"No session {session}.")
        await cur.execute(
            """SELECT count(*) FILTER (WHERE session_id = %s) AS tasks_added,
                      (SELECT count(*) FROM task_events WHERE session_id = %s AND old_status IS NOT NULL)
                        AS task_changes,
                      (SELECT count(*) FROM decisions WHERE session_id = %s) AS decisions_added
                 FROM tasks""", (session, session, session))
        return _jsonable(row) | await cur.fetchone()


@mcp.tool()
async def cairn_search(query: str, project: str | None = None, include_closed: bool = True,
                       limit: int = 20) -> dict[str, Any]:
    """Find tasks, decisions and session summaries containing the words in query
    (case-insensitive, all words must match). Optionally limit to one project."""
    words = [w for w in query.split() if w]
    if not words:
        raise ToolError("Empty query.")
    limit = max(1, min(limit, 100))

    def where(cols: str) -> tuple[str, list[Any]]:
        clauses = [f"concat_ws(' ', {cols}) ILIKE %s" for _ in words]
        args: list[Any] = [f"%{w}%" for w in words]
        if project:
            clauses.append("project = %s")
            args.append(project)
        return " AND ".join(clauses), args

    async with db() as cur:
        w, a = where("title, detail, blocker, array_to_string(tags, ' ')")
        if not include_closed:
            w += " AND status NOT IN ('done', 'dropped')"
        await cur.execute(f"SELECT id, project, title, status, priority, updated_at FROM tasks "
                          f"WHERE {w} ORDER BY updated_at DESC LIMIT %s", (*a, limit))
        tasks = await cur.fetchall()
        w, a = where("decision, rationale, alternatives, array_to_string(tags, ' ')")
        await cur.execute(f"SELECT id, project, decision, rationale, superseded_by, created_at "
                          f"FROM decisions WHERE {w} ORDER BY created_at DESC LIMIT %s", (*a, limit))
        decisions = await cur.fetchall()
        w, a = where("summary, next_step")
        await cur.execute(f"SELECT id, project, opened_at, summary, next_step FROM sessions "
                          f"WHERE {w} ORDER BY opened_at DESC LIMIT %s", (*a, limit))
        sessions = await cur.fetchall()
    return {"tasks": [_jsonable(r) for r in tasks],
            "decisions": [_jsonable(r) for r in decisions],
            "sessions": [_jsonable(r) for r in sessions]}


# --- HTTP ------------------------------------------------------------------------------


@mcp.custom_route("/health", methods=["GET"])
async def health(_request: Request) -> JSONResponse:
    try:
        async with db() as cur:
            await cur.execute("SELECT count(*) AS projects FROM projects")
            row = await cur.fetchone()
        return JSONResponse({"status": "ok", "projects": row["projects"]})
    except Exception as exc:  # noqa: BLE001 - report any database failure
        return JSONResponse({"status": "error", "error": type(exc).__name__}, status_code=503)


class BearerAuth:
    """Every path but /health needs Authorization: Bearer <CAIRN_TOKEN>."""

    def __init__(self, app, token: str):
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") != "/health":
            auth = dict(scope.get("headers") or []).get(b"authorization", b"")
            scheme, _, given = auth.partition(b" ")
            if scheme.lower() != b"bearer" or not hmac.compare_digest(given.strip(), self.token):
                resp = JSONResponse({"error": "unauthorized"}, status_code=401,
                                    headers={"WWW-Authenticate": "Bearer"})
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


def main() -> None:
    logging.basicConfig(level=os.environ.get("CAIRN_LOG_LEVEL", "INFO"),
                        format="%(levelname)s %(name)s: %(message)s")
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(ALLOWED_HOSTS),
        allowed_hosts=ALLOWED_HOSTS + [f"127.0.0.1:{PORT}", f"localhost:{PORT}"],
        allowed_origins=[f"https://{h}" for h in ALLOWED_HOSTS],
    )
    app = mcp.streamable_http_app(stateless_http=True, json_response=True,
                                  transport_security=security, host=BIND)
    uvicorn.run(BearerAuth(app, TOKEN), host=BIND, port=PORT, proxy_headers=True,
                forwarded_allow_ips="127.0.0.1", log_level="warning")


if __name__ == "__main__":
    main()
