"""Built-in Local Model Context Protocol (MCP) Server for Verice v0.3.

Exposes Verice's Epistemic SQLite Compiler, Authorizer-Sandboxed Read-Only SQL, Multi-Hop
Evidence Lookup and Deterministic Invariant + Falsification Verifier over standard JSON-RPC 2.0.
Human Epistemic Ledger judgments can be read but not written from here: an AI client must not be able to
record a "human" decision that overrides a verdict. Only the analyst can, from the Verice interface.
Folders are read only if the user chose them, by linking them to a Project in Verice or with `--allow-folder`:
an AI client may be misled by a document it reads, so it cannot pick a folder by itself.
- `stdio` transport (`python -m verice --mcp` or `python -m verice.mcp_server`) for Claude Desktop,
  LM Studio, Cursor, OpenCode, and local CLI agents (supports both newline-delimited JSON-RPC and
  `Content-Length` framed streams).
- Loopback HTTP JSON-RPC (`POST /api/mcp` on `127.0.0.1` with `X-Verice: 1`).

Pure Python 3.11+ stdlib + core `verice` modules. Zero imports from `verice.vestiti`.
"""
from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
import os
from pathlib import Path
import sys
from typing import Any, BinaryIO

from . import VERSIONE
from . import epistemic as EP
from . import i18n, indice_progetto, motori
from .impostazioni import Impostazioni
from .locale import cartella_dati
from .progetti import ErroreProgetto, Progetti

SUPPORTED_MCP_VERSIONS = ("2025-03-26", "2024-11-05")
DEFAULT_MCP_VERSION = "2024-11-05"
MAX_CLAIMS_PER_CALL = 60


class FolderNotAllowedError(ValueError):
    """The client asked for a folder that the user has not chosen."""

    def __init__(self, folder: str):
        super().__init__(
            f"Folder not allowed: {folder!r}. Only the user can allow it, by linking it to a Project in Verice "
            "or by starting this server with --allow-folder."
        )


MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "verice_list_workspaces",
        "description": (
            "List local Verice Project workspaces and their compiled epistemic.sqlite summaries "
            "(active/superseded documents, materialized SQL tables, spans, waivers, coverage gaps)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "verice_compile_folder",
        "description": (
            "Compile a read-only local folder (PDFs, 50k-row XLSX/CSV spreadsheets, revisioned DOCX, "
            "Markdown, Nmap/Trivy/Semgrep/Bandit reports) into a Verice Project workspace's "
            "epistemic.sqlite (0 LLM calls, automatic secret masking). Only folders already linked in Verice, or "
            "inside one the user passed with --allow-folder, are accepted."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "folder_path": {
                    "type": "string",
                    "description": "Absolute local directory path to index in read-only mode.",
                },
                "workspace_name": {
                    "type": "string",
                    "description": "Optional human-readable workspace name (created or reused).",
                },
                "project_id": {
                    "type": "string",
                    "description": "Optional existing project_id to re-compile. Its linked folder cannot be changed.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "verice_query_sql",
        "description": (
            "Execute an authorizer-sandboxed, read-only SQLite SELECT query (500ms timeout) over a "
            "workspace's epistemic.sqlite (tables: documents, spans, tables_meta, tbl_t1..tbl_tN, "
            "claims, xrefs, coverage_gaps, human_ledger)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Target Verice project_id."},
                "sql": {"type": "string", "description": "Single read-only SELECT or WITH ... SELECT query."},
                "max_rows": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
            },
            "required": ["project_id", "sql"],
            "additionalProperties": False,
        },
    },
    {
        "name": "verice_lookup_evidence",
        "description": (
            "Retrieve secret-masked verbatim evidence spans ([S#], [T#:r#], [F#]) with 1-hop joined "
            "waivers/exceptions, revision currency, or a window of materialized spreadsheet rows."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Target Verice project_id."},
                "query": {"type": "string", "description": "Entity code (e.g. IR-01, AST-0950, CVE-...) or FTS query."},
                "span_id": {"type": "string", "description": "Optional exact span ID (e.g. S12, T1:r4, F2) to inspect."},
                "table_id": {"type": "string", "description": "Optional table ID (e.g. T1) to inspect rows."},
                "focus_row": {"type": "integer", "minimum": 1, "description": "Optional 1-indexed row focus for table_id."},
                "include_superseded": {"type": "boolean", "default": False},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 30, "default": 8},
            },
            "required": ["project_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "verice_verify_claims",
        "description": (
            "Verify a draft paragraph, compliance checklist, or explicit array of claims against "
            "active compiled evidence, returning tri-state verdicts (VERIFIED, CONFIRMED_CONFLICT, "
            "COVERAGE_UNKNOWN) with exact [S#]/[T#:r#] citations and coverage disclosures."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Target Verice project_id."},
                "draft_text": {"type": "string", "description": "Draft report, checklist, or Markdown table to audit."},
                "claims": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional explicit list of atomic claims (used instead of splitting draft_text).",
                },
                "use_local_llm": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, escalate ambiguous prose claims to local Prosecutor -> Defender.",
                },
                "model": {"type": "string", "description": "Optional local model tag when use_local_llm is true."},
            },
            "required": ["project_id"],
            "additionalProperties": False,
        },
    },
]


class VericeMCPDispatcher:
    """Stateless JSON-RPC 2.0 MCP handler backed by a local Verice data directory."""

    def __init__(
        self,
        data_dir: Path | None = None,
        *,
        progetti: Progetti | None = None,
        allowed_folders: Sequence[str] = (),
    ):
        self.data_dir = Path(data_dir) if data_dir is not None else cartella_dati()
        self.progetti = progetti if progetti is not None else Progetti(self.data_dir)
        self.impostazioni = Impostazioni(self.data_dir)
        # As the user wrote it (links included) and as it really is on disk
        self.allowed_folders = [(_plain_path(f), indice_progetto.valida_cartella_locale(f)) for f in allowed_folders]

    def _authorize_folder(self, folder: str) -> str:
        """Return the folder to read if the user chose it. Until then the path is compared as text only: touching
        it would tell the client whether it exists and, for a Windows network path, send the user's credentials."""
        asked = _plain_path(folder)
        if any(asked == _plain_path(p["cartella_locale"]) for p in self.progetti.elenco() if p.get("cartella_locale")):
            return folder
        for as_written, real in self.allowed_folders:
            if asked.is_relative_to(as_written) or asked.is_relative_to(_plain_path(str(real))):
                target = indice_progetto.valida_cartella_locale(folder)
                if target.is_relative_to(real):     # a link inside the allowed folder may lead out of it
                    return str(target)
        raise FolderNotAllowedError(folder)

    def _open_workspace(self, pid: str) -> EP.EpistemicStore:
        clean_pid = str(pid or "").strip()
        if not clean_pid or not self.progetti.esiste(clean_pid):
            raise KeyError(f"Workspace project_id {clean_pid!r} not found.")
        return EP.compile_project_tier0(self.data_dir, self.progetti, clean_pid)

    def call_tool(self, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
        args = dict(arguments or {})

        if name == "verice_list_workspaces":
            workspaces = []
            for p in self.progetti.elenco():
                pid = p["id"]
                db_file = EP.project_epistemic_path(self.data_dir, pid)
                summary = None
                if db_file.is_file():
                    with EP.EpistemicStore(db_file) as st:
                        summary = st.summary()
                workspaces.append({
                    "project_id": pid,
                    "name": p.get("nome", ""),
                    "local_folder": p.get("cartella_locale"),
                    "uploaded_files": len(p.get("file") or ()),
                    "compiled": summary is not None,
                    "summary": summary,
                })
            return {"workspaces": workspaces}

        if name == "verice_compile_folder":
            pid = str(args.get("project_id") or "").strip()
            folder = str(args.get("folder_path") or "").strip()
            ws_name = str(args.get("workspace_name") or "").strip()

            if pid:
                if not self.progetti.esiste(pid):
                    raise KeyError(f"Workspace project_id {pid!r} not found.")
                linked = self.progetti.leggi(pid).get("cartella_locale")
                if folder and (not linked or _plain_path(folder) != _plain_path(linked)):
                    raise FolderNotAllowedError(folder)     # the analyst's Project must keep the documents they chose
            else:
                if not folder:
                    raise ValueError("Provide either 'folder_path' or an existing 'project_id'.")
                folder = self._authorize_folder(folder)
                existing = next(
                    (
                        p for p in self.progetti.elenco()
                        if p.get("cartella_locale") and _plain_path(p["cartella_locale"]) == _plain_path(folder)
                    ),
                    None,
                )
                if existing is not None:
                    pid = existing["id"]
                else:
                    inferred_name = ws_name or (Path(folder).name or "Workspace")[:80]
                    created = self.progetti.crea(inferred_name, "", folder)
                    pid = created["id"]

            with self._open_workspace(pid) as store:
                return {
                    "project_id": pid,
                    "summary": store.summary(),
                    "tables": EP.list_tables_schema(store, include_superseded=False),
                }

        if name == "verice_query_sql":
            pid = str(args.get("project_id") or "")
            sql = str(args.get("sql") or "")
            max_rows = max(1, min(int(args.get("max_rows") or 100), 500))
            with self._open_workspace(pid) as store:
                return EP.query_table_sql(store, sql, max_rows=max_rows)

        if name == "verice_lookup_evidence":
            pid = str(args.get("project_id") or "")
            span_id = str(args.get("span_id") or "").strip()
            table_id = str(args.get("table_id") or "").strip()
            query = str(args.get("query") or "").strip()
            inc_sup = bool(args.get("include_superseded", False))
            top_k = max(1, min(int(args.get("top_k") or 8), 30))

            with self._open_workspace(pid) as store:
                if span_id:
                    sp = EP.inspect_span(store, span_id.strip("[]"))
                    if sp is None:
                        raise KeyError(f"Span {span_id!r} not found.")
                    return {"mode": "span", "span": sp}
                if table_id:
                    focus = int(args["focus_row"]) if args.get("focus_row") is not None else 1
                    tw = EP.inspect_table_window(store, table_id, focus_row=focus, radius=20)
                    if tw is None:
                        raise KeyError(f"Table {table_id!r} not found.")
                    return {"mode": "table_window", "table": tw}
                if not query:
                    return {
                        "mode": "overview",
                        "summary": store.summary(),
                        "tables": EP.list_tables_schema(store, include_superseded=inc_sup),
                    }
                res = EP.lookup_entity(
                    store,
                    query,
                    include_superseded=inc_sup,
                    follow_waivers=True,
                    top_k=top_k,
                )
                cov = EP.verify_absence_against_coverage(store, query)
                return {"mode": "lookup", **res, "coverage": cov}

        if name == "verice_verify_claims":
            pid = str(args.get("project_id") or "")
            explicit_claims = args.get("claims")
            draft_text = str(args.get("draft_text") or "")
            use_llm = bool(args.get("use_local_llm", False))
            model_tag = str(args.get("model") or "").strip()
            locale = i18n.normalize_locale(self.impostazioni.locale())

            llm_fn = None
            if use_llm:
                llm_fn = _build_optional_local_llm(model_tag)

            with self._open_workspace(pid) as store:
                not_checkable = 0
                if isinstance(explicit_claims, list) and explicit_claims:
                    asked = [str(c) for c in explicit_claims if str(c).strip()]
                    verdicts = [
                        EP.verify_claim(store, c, llm_call=llm_fn, locale=locale)
                        for c in asked[:MAX_CLAIMS_PER_CALL]
                    ]
                    unchecked = len(asked) - len(verdicts)
                elif draft_text.strip():
                    verdicts = []
                    unchecked = 0
                    for ev in EP.audit_draft_stream(store, draft_text, llm_call=llm_fn, locale=locale):
                        if ev.get("type") == "claim_verdict":
                            verdicts.append(ev["item"])
                        elif ev.get("type") == "complete":
                            unchecked = ev["summary"]["claims_unchecked"]
                            not_checkable = ev["summary"]["sentences_not_checkable"]
                else:
                    raise ValueError("Provide either 'draft_text' or a non-empty 'claims' array.")

                return {
                    "project_id": pid,
                    "summary": {
                        "total_claims": len(verdicts),
                        "claims_unchecked": unchecked,
                        "sentences_not_checkable": not_checkable,
                        "confirmed_conflicts": sum(1 for v in verdicts if v["verdict"] == EP.VERDICT_CONFLICT),
                        "coverage_unknowns": sum(1 for v in verdicts if v["verdict"] == EP.VERDICT_UNKNOWN),
                        "verified_claims": sum(1 for v in verdicts if v["verdict"] == EP.VERDICT_VERIFIED),
                    },
                    "results": verdicts,
                }

        raise KeyError(f"Unknown MCP tool: {name!r}")

    def handle_jsonrpc(self, payload: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Process a single JSON-RPC 2.0 request/notification or batch."""
        if isinstance(payload, list):
            if not payload:
                return _rpc_error(None, -32600, "Invalid empty JSON-RPC batch.")
            responses = [r for item in payload if (r := self._handle_one(item)) is not None]
            return responses or None
        return self._handle_one(payload)

    def _handle_one(self, req: Any) -> dict[str, Any] | None:
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
            req_id = req.get("id") if isinstance(req, dict) else None
            return _rpc_error(req_id, -32600, "Invalid Request: expected JSON-RPC 2.0 object.")

        is_notification = "id" not in req
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        if not isinstance(method, str) or not method:
            return None if is_notification else _rpc_error(req_id, -32600, "Missing method name.")

        if is_notification:
            # Standard MCP notifications: notifications/initialized, notifications/cancelled, etc.
            return None

        if method == "initialize":
            client_ver = str(params.get("protocolVersion") or "")
            negotiated = client_ver if client_ver in SUPPORTED_MCP_VERSIONS else DEFAULT_MCP_VERSION
            return _rpc_result(req_id, {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "verice-epistemic-mcp",
                    "version": VERSIONE,
                },
            })

        if method == "ping":
            return _rpc_result(req_id, {})

        if method == "tools/list":
            return _rpc_result(req_id, {"tools": MCP_TOOLS})

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments")
            if not any(t["name"] == tool_name for t in MCP_TOOLS):
                return _rpc_error(req_id, -32602, f"Unknown tool: {tool_name!r}")
            try:
                out = self.call_tool(tool_name, tool_args if isinstance(tool_args, dict) else {})
                text_json = json.dumps(out, ensure_ascii=False, indent=2)
                return _rpc_result(req_id, {
                    "content": [{"type": "text", "text": text_json}],
                    "structuredContent": out,
                    "isError": False,
                })
            except (
                KeyError,
                ValueError,
                ErroreProgetto,
                EP.EpistemicSQLError,
                EP.EpistemicSQLTimeoutError,
            ) as e:
                err_obj = {"error": type(e).__name__, "detail": str(e)}
                return _rpc_result(req_id, {
                    "content": [{"type": "text", "text": json.dumps(err_obj, ensure_ascii=False)}],
                    "structuredContent": err_obj,
                    "isError": True,
                })

        return _rpc_error(req_id, -32601, f"Method not found: {method!r}")


def _plain_path(folder: str) -> Path:
    """Absolute path for comparisons, computed without touching the disk or the network."""
    return Path(os.path.normcase(os.path.abspath(os.path.expanduser(folder.strip()))))


def _rpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _build_optional_local_llm(model_tag: str):
    discovered = motori.scopri()
    if not discovered:
        return None
    engine = None
    chosen_model = model_tag
    if chosen_model:
        engine = next((m for m in discovered if chosen_model in m.modelli), None)
    if engine is None:
        engine = next((m for m in discovered if m.modelli), None)
        if engine is None:
            return None
        if not chosen_model:
            chosen_model = engine.modelli[0]

    def _call(msgs: list[dict], schema: dict) -> str:
        txt, _ = motori.chat_completa(engine, chosen_model, msgs, temperatura=0.0, max_token=EP.ANSWER_TOKENS, schema=schema)
        return txt

    return _call


# ---------- Stdio Transport (Newline JSON-RPC & Content-Length Framing) ----------

def _read_stdio_message(stream: BinaryIO) -> tuple[Any, str] | None:
    """Read one JSON-RPC message from `stream`, auto-detecting framing (`jsonl` vs `headers`)."""
    while True:
        first_line = stream.readline()
        if not first_line:
            return None
        stripped = first_line.strip()
        if not stripped:
            continue

        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            # Consume remaining headers up to blank line
            while True:
                hdr = stream.readline()
                if not hdr or not hdr.strip():
                    break
            body = stream.read(length)
            if not body:
                return None
            return json.loads(body.decode("utf-8")), "headers"

        return json.loads(stripped.decode("utf-8")), "jsonl"


def _write_stdio_message(stream: BinaryIO, payload: Any, framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framing == "headers":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def run_stdio_server(
    *,
    data_dir: Path | None = None,
    allowed_folders: Sequence[str] = (),
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
) -> int:
    """Run the Verice MCP server loop over `stdio` until EOF."""
    dispatcher = VericeMCPDispatcher(data_dir=data_dir, allowed_folders=allowed_folders)
    in_stream = stdin if stdin is not None else sys.stdin.buffer
    out_stream = stdout if stdout is not None else sys.stdout.buffer

    while True:
        try:
            read_res = _read_stdio_message(in_stream)
        except json.JSONDecodeError as e:
            _write_stdio_message(
                out_stream,
                _rpc_error(None, -32700, f"Parse error: {e.msg}"),
                "jsonl",
            )
            continue
        if read_res is None:
            return 0
        msg, framing = read_res
        resp = dispatcher.handle_jsonrpc(msg)
        if resp is not None:
            _write_stdio_message(out_stream, resp, framing)


def add_allow_folder_option(parser: argparse.ArgumentParser) -> None:
    def folder(value: str) -> str:
        try:
            indice_progetto.valida_cartella_locale(value)
            return value
        except indice_progetto.ErroreCartella as e:
            raise argparse.ArgumentTypeError(str(e)) from None

    parser.add_argument(
        "--allow-folder", action="append", default=[], metavar="FOLDER", type=folder,
        help="let MCP clients read this folder and its subfolders (repeatable); folders linked in Verice are always allowed",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m verice.mcp_server",
        description="Run Verice v0.3 local Epistemic MCP server over stdio.",
    )
    parser.add_argument("--data-dir", default=None, help="Optional Verice data directory override.")
    add_allow_folder_option(parser)
    args = parser.parse_args(argv)
    return run_stdio_server(data_dir=Path(args.data_dir) if args.data_dir else None, allowed_folders=args.allow_folder)


if __name__ == "__main__":
    raise SystemExit(main())
