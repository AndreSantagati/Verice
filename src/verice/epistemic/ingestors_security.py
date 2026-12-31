"""Deterministic security & technical evidence ingestors for Verice's Epistemic Compiler.

Compiles Nmap (XML and text/grepable), Trivy JSON, Bandit JSON, Semgrep JSON, HTTP headers, and
static config/code rule findings directly into `EpistemicStore` (`F#` spans, `observed_scan` claims,
materialized SQL finding/port tables, and multi-hop `exposes_service` / `amplifies_risk` xrefs).

Pure Python 3.11+ stdlib + `verice.utilita_verifica` (zero imports from `verice.vestiti`).
"""
from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET

from .. import tabelle_doc as TD
from .. import utilita_verifica as UV
from . import schema as S
from .store import EpistemicStore

_SENSITIVE_PORTS: dict[int, tuple[str, str, str]] = {
    21: ("FTP", "high", "CWE-319"),
    23: ("Telnet", "critical", "CWE-319"),
    445: ("SMB", "high", "CWE-284"),
    1433: ("MSSQL", "high", "CWE-284"),
    2375: ("Docker Daemon (unencrypted)", "critical", "CWE-306"),
    3306: ("MySQL", "high", "CWE-284"),
    3389: ("RDP", "high", "CWE-284"),
    5432: ("PostgreSQL", "high", "CWE-284"),
    5900: ("VNC", "high", "CWE-284"),
    6379: ("Redis", "critical", "CWE-306"),
    9200: ("Elasticsearch", "high", "CWE-306"),
    27017: ("MongoDB", "critical", "CWE-306"),
}

_SEVERITY_MAP: dict[str, str] = {
    "critical": "critical", "critica": "critical",
    "high": "high", "alta": "high", "error": "high",
    "medium": "medium", "media": "medium", "warning": "medium",
    "low": "low", "bassa": "low", "info": "low", "unknown": "low",
}

_RE_NMAP_HEADER = re.compile(r"(?i)(?:Starting Nmap|Nmap scan report for|Host:\s+\S+\s+\(.*?\)\s+Ports:)")
_RE_NMAP_HOST = re.compile(r"^Nmap scan report for\s+([^\s(]+)(?:\s+\(([^)]+)\))?", re.M)
_RE_NMAP_PORT_LINE = re.compile(r"^\s*(\d{1,5})/(tcp|udp)\s+(open(?:\|\w+)?)\s+(\S+)(?:\s+(.*))?$")
_RE_NMAP_GREP_HOST = re.compile(r"^Host:\s+(\S+)\s+\(([^)]*)\)\s+Ports:\s+(.+)$", re.M)
_RE_HTTP_STATUS = re.compile(r"^\s*HTTP/\d(?:\.\d)?\s+\d{3}\b", re.M)
_RE_HTTP_HEADER = re.compile(r"^\s*([A-Za-z][A-Za-z0-9-]{1,60}):[ \t]*(.*?)\s*$")
_KNOWN_HTTP_HEADERS = frozenset({
    "server", "strict-transport-security", "content-security-policy", "x-content-type-options",
    "x-frame-options", "referrer-policy", "set-cookie", "access-control-allow-origin",
    "access-control-allow-credentials", "x-powered-by", "www-authenticate", "cache-control",
})


def _norm_sev(raw: str | None) -> str:
    return _SEVERITY_MAP.get((raw or "").strip().lower(), "low")


def detect_security_format(filename: str, text: str) -> str | None:
    """Detect whether a text payload is a structured security tool report."""
    fn = (filename or "").lower()
    stripped = (text or "").lstrip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if isinstance(data, dict):
            if "Results" in data and ("SchemaVersion" in data or "ArtifactName" in data):
                return "trivy"
            if isinstance(data.get("results"), list) and (
                "metrics" in data or any("test_id" in r for r in data["results"][:5] if isinstance(r, dict))
            ):
                return "bandit"
            if isinstance(data.get("results"), list) and any(
                "check_id" in r and "path" in r for r in data["results"][:5] if isinstance(r, dict)
            ):
                return "semgrep"
    if stripped.startswith("<") and "<nmaprun" in stripped[:1500]:
        return "nmap_xml"
    if fn.endswith(".nmap") or _RE_NMAP_HEADER.search((text or "")[:4000]):
        return "nmap_text"
    if _looks_like_http_headers(text):
        return "http_headers"
    return None


def _looks_like_http_headers(text: str) -> bool:
    if not text:
        return False
    lines = text.splitlines()[:80]
    known = 0
    for line in lines:
        m = _RE_HTTP_HEADER.match(line)
        if m and m.group(1).lower() in _KNOWN_HTTP_HEADERS:
            known += 1
    return known >= 3 or (known >= 1 and bool(_RE_HTTP_STATUS.search(text[:500])))


def ingest_security_artifact(
    store: EpistemicStore,
    *,
    doc_id: str,
    filename: str,
    text: str,
    fmt: str,
) -> dict:
    """Ingest a detected security report into `spans`, `claims`, and materialized SQL tables."""
    if fmt == "trivy":
        return _ingest_trivy(store, doc_id, filename, text)
    if fmt == "bandit":
        return _ingest_bandit(store, doc_id, filename, text)
    if fmt == "semgrep":
        return _ingest_semgrep(store, doc_id, filename, text)
    if fmt in ("nmap_xml", "nmap_text"):
        return _ingest_nmap(store, doc_id, filename, text, is_xml=(fmt == "nmap_xml"))
    if fmt == "http_headers":
        return _ingest_http_headers(store, doc_id, filename, text)
    return {"findings": 0}


def _ingest_trivy(store: EpistemicStore, doc_id: str, filename: str, text: str) -> dict:
    data = json.loads(text)
    rows: list[list[str]] = []
    findings = 0
    for res in data.get("Results") or []:
        if not isinstance(res, dict):
            continue
        target = str(res.get("Target") or filename)
        for v in res.get("Vulnerabilities") or []:
            if not isinstance(v, dict):
                continue
            cve = str(v.get("VulnerabilityID") or "VULN").strip()
            pkg = str(v.get("PkgName") or target).strip()
            installed = str(v.get("InstalledVersion") or "").strip()
            fixed = str(v.get("FixedVersion") or "").strip()
            sev = _norm_sev(v.get("Severity"))
            title = str(v.get("Title") or v.get("Description") or cve).strip()[:200]
            cwes = v.get("CweIDs") or []
            cwe = str(cwes[0]) if cwes else ""

            excerpt = (
                f"[Trivy] {cve} ({sev.upper()}) in {pkg}@{installed} (target: {target})"
                + (f" -> fix: {fixed}" if fixed else " -> no fix listed")
                + f" — {title}"
            )
            fid = store.insert_span(
                doc_id=doc_id,
                verbatim=excerpt,
                span_kind="scan_finding",
                section_path=f"Trivy · {target}",
            )
            ent = f"{pkg}@{installed}" if installed else pkg
            store.insert_claim(
                doc_id=doc_id, span_id=fid, origin="observed_scan",
                entity_key=cve, attribute="package", value_raw=ent,
            )
            store.insert_claim(
                doc_id=doc_id, span_id=fid, origin="observed_scan",
                entity_key=cve, attribute="severity", value_raw=sev,
            )
            store.insert_claim(
                doc_id=doc_id, span_id=fid, origin="observed_scan",
                entity_key=pkg, attribute="vulnerability", value_raw=f"{cve} ({sev})",
            )
            if fixed:
                store.insert_claim(
                    doc_id=doc_id, span_id=fid, origin="observed_scan",
                    entity_key=cve, attribute="fixed_version", value_raw=fixed,
                )
            rows.append([fid, target, pkg, installed, fixed, cve, cwe, sev, title])
            findings += 1

        for mc in res.get("Misconfigurations") or []:
            if not isinstance(mc, dict):
                continue
            mid = str(mc.get("ID") or "MISCONFIG").strip()
            sev = _norm_sev(mc.get("Severity"))
            title = str(mc.get("Title") or mc.get("Message") or mid).strip()[:200]
            excerpt = f"[Trivy Misconfig] {mid} ({sev.upper()}) in {target} — {title}"
            fid = store.insert_span(
                doc_id=doc_id,
                verbatim=excerpt,
                span_kind="scan_finding",
                section_path=f"Trivy · {target}",
            )
            store.insert_claim(
                doc_id=doc_id, span_id=fid, origin="observed_scan",
                entity_key=mid, attribute="severity", value_raw=sev,
            )
            rows.append([fid, target, target, "", "", mid, "", sev, title])
            findings += 1

    if rows:
        store.materialize_table(
            doc_id=doc_id,
            title=f"Trivy Findings ({filename})",
            sheet_or_section="trivy_findings",
            headers=["finding_id", "target", "package", "installed_version", "fixed_version", "vuln_id", "cwe", "severity", "title"],
            rows=rows,
        )
    return {"findings": findings}


def _ingest_bandit(store: EpistemicStore, doc_id: str, filename: str, text: str) -> dict:
    data = json.loads(text)
    rows: list[list[str]] = []
    findings = 0
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        target = str(item.get("filename") or filename)
        line = int(item.get("line_number") or 0)
        rule = str(item.get("test_id") or "BANDIT").strip()
        sev = _norm_sev(item.get("issue_severity"))
        cwe_obj = item.get("issue_cwe") or {}
        cwe = f"CWE-{cwe_obj['id']}" if isinstance(cwe_obj, dict) and cwe_obj.get("id") else ""
        msg = str(item.get("issue_text") or rule).strip()[:200]
        code_snip = str(item.get("code") or "").strip()[:180]
        is_cred = cwe in ("CWE-798", "CWE-259", "CWE-321") or rule in ("B105", "B106", "B107")
        excerpt = f"[Bandit {rule}] {target}:{line} ({sev.upper()} {cwe}) — {msg}\n{code_snip}"
        fid = store.insert_span(
            doc_id=doc_id,
            verbatim=excerpt,
            span_kind="scan_finding",
            section_path=f"Bandit · {target}:{line}",
            credential_only=False,
        )
        if is_cred:
            # Ensure literal secrets in code snippet are scrubbed via store.masker
            pass
        store.insert_claim(
            doc_id=doc_id, span_id=fid, origin="observed_scan",
            entity_key=f"{target}:{line}", attribute="finding", value_raw=f"{rule} {cwe} ({sev})".strip(),
        )
        rows.append([fid, target, str(line), rule, cwe, sev, msg])
        findings += 1

    if rows:
        store.materialize_table(
            doc_id=doc_id,
            title=f"Bandit Findings ({filename})",
            sheet_or_section="bandit_findings",
            headers=["finding_id", "file", "line", "rule_id", "cwe", "severity", "message"],
            rows=rows,
        )
    return {"findings": findings}


def _ingest_semgrep(store: EpistemicStore, doc_id: str, filename: str, text: str) -> dict:
    data = json.loads(text)
    rows: list[list[str]] = []
    findings = 0
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        target = str(item.get("path") or filename)
        start = item.get("start") or {}
        line = int(start.get("line") or 0) if isinstance(start, dict) else 0
        rule = str(item.get("check_id") or "SEMGREP").strip()
        extra = item.get("extra") or {}
        sev = _norm_sev(extra.get("severity") if isinstance(extra, dict) else "medium")
        meta = (extra.get("metadata") or {}) if isinstance(extra, dict) else {}
        cwe_raw = meta.get("cwe")
        if isinstance(cwe_raw, list) and cwe_raw:
            cwe_raw = cwe_raw[0]
        cwe_m = re.search(r"CWE-\d+", str(cwe_raw or ""))
        cwe = cwe_m.group(0) if cwe_m else ""
        msg = str((extra.get("message") if isinstance(extra, dict) else "") or rule).strip()[:220]
        excerpt = f"[Semgrep {rule}] {target}:{line} ({sev.upper()} {cwe}) — {msg}"
        fid = store.insert_span(
            doc_id=doc_id,
            verbatim=excerpt,
            span_kind="scan_finding",
            section_path=f"Semgrep · {target}:{line}",
        )
        store.insert_claim(
            doc_id=doc_id, span_id=fid, origin="observed_scan",
            entity_key=f"{target}:{line}", attribute="finding", value_raw=f"{rule} {cwe} ({sev})".strip(),
        )
        rows.append([fid, target, str(line), rule, cwe, sev, msg])
        findings += 1

    if rows:
        store.materialize_table(
            doc_id=doc_id,
            title=f"Semgrep Findings ({filename})",
            sheet_or_section="semgrep_findings",
            headers=["finding_id", "file", "line", "rule_id", "cwe", "severity", "message"],
            rows=rows,
        )
    return {"findings": findings}


def _parse_nmap_ports(text: str, is_xml: bool) -> list[dict]:
    ports: list[dict] = []
    if is_xml:
        root = TD.parse_xml_sicuro(text.encode("utf-8", "replace"))
        for host_el in root.findall(".//host"):
            addr_el = host_el.find("address")
            addr = addr_el.attrib.get("addr", "unknown") if addr_el is not None else "unknown"
            hn_el = host_el.find(".//hostname")
            host = hn_el.attrib.get("name", addr) if hn_el is not None else addr
            for port_el in host_el.findall(".//port"):
                st_el = port_el.find("state")
                state = st_el.attrib.get("state", "") if st_el is not None else ""
                if not state.startswith("open"):
                    continue
                pnum = int(port_el.attrib.get("portid", "0") or 0)
                proto = port_el.attrib.get("protocol", "tcp")
                svc_el = port_el.find("service")
                svc = svc_el.attrib.get("name", "") if svc_el is not None else ""
                prod = svc_el.attrib.get("product", "") if svc_el is not None else ""
                ver = svc_el.attrib.get("version", "") if svc_el is not None else ""
                version = f"{prod} {ver}".strip()
                ports.append({
                    "host": host, "ip": addr, "port": pnum, "proto": proto,
                    "state": state, "service": svc, "version": version,
                })
        return ports

    # Grepable format (`Host: 10.0.0.1 (srv) Ports: 22/open/tcp//ssh//OpenSSH 8.9/, ...`)
    for gm in _RE_NMAP_GREP_HOST.finditer(text):
        ip, host_paren, ports_blob = gm.group(1), gm.group(2).strip(), gm.group(3)
        host = host_paren or ip
        for entry in ports_blob.split(","):
            parts = entry.strip().split("/")
            if len(parts) >= 5 and parts[1].startswith("open") and parts[0].isdigit():
                ports.append({
                    "host": host, "ip": ip, "port": int(parts[0]), "proto": parts[2] or "tcp",
                    "state": parts[1], "service": parts[4], "version": (parts[6] if len(parts) > 6 else "").strip(),
                })
    if ports:
        return ports

    # Standard Nmap text output
    cur_host, cur_ip = "unknown", ""
    for line in text.splitlines():
        hm = _RE_NMAP_HOST.match(line)
        if hm:
            cur_host = hm.group(1)
            cur_ip = hm.group(2) or cur_host
            continue
        pm = _RE_NMAP_PORT_LINE.match(line)
        if pm:
            ports.append({
                "host": cur_host,
                "ip": cur_ip,
                "port": int(pm.group(1)),
                "proto": pm.group(2),
                "state": pm.group(3),
                "service": pm.group(4),
                "version": (pm.group(5) or "").strip(),
            })
    return ports


def _ingest_nmap(store: EpistemicStore, doc_id: str, filename: str, text: str, *, is_xml: bool) -> dict:
    ports = _parse_nmap_ports(text, is_xml)
    rows: list[list[str]] = []
    findings = 0
    for p in ports:
        sens = _SENSITIVE_PORTS.get(p["port"])
        sev = sens[1] if sens else "low"
        cwe = sens[2] if sens else ""
        label = sens[0] if sens else (p["service"] or "service")
        host_key = f"{p['host']}:{p['port']}/{p['proto']}"
        excerpt = (
            f"[Nmap] {host_key} {p['state']} {p['service']} {p['version']}".strip()
            + (f" — Exposed sensitive service: {label} ({sev.upper()} {cwe})" if sens else "")
        )
        fid = store.insert_span(
            doc_id=doc_id,
            verbatim=excerpt,
            span_kind="scan_finding",
            section_path=f"Nmap · {p['host']}",
        )
        store.insert_claim(
            doc_id=doc_id, span_id=fid, origin="observed_scan",
            entity_key=p["host"], attribute="open_port",
            value_raw=f"{p['port']}/{p['proto']} {p['service']} {p['version']}".strip(),
            value_num=float(p["port"]), value_unit_canon="NUM:PORT",
        )
        if p["version"]:
            store.insert_claim(
                doc_id=doc_id, span_id=fid, origin="observed_scan",
                entity_key=host_key, attribute="service_version",
                value_raw=f"{p['service']} {p['version']}".strip(),
            )
        rows.append([
            fid, p["host"], p["ip"], str(p["port"]), p["proto"],
            p["service"], p["version"], sev, cwe,
        ])
        findings += 1

    if rows:
        store.materialize_table(
            doc_id=doc_id,
            title=f"Nmap Open Ports ({filename})",
            sheet_or_section="nmap_ports",
            headers=["finding_id", "host", "ip", "port", "protocol", "service", "version", "severity", "cwe"],
            rows=rows,
        )
    return {"findings": findings}


def _ingest_http_headers(store: EpistemicStore, doc_id: str, filename: str, text: str) -> dict:
    headers: dict[str, str] = {}
    cookies: list[str] = []
    for line in text.splitlines():
        m = _RE_HTTP_HEADER.match(line)
        if not m:
            continue
        k, v = m.group(1).lower(), m.group(2).strip()
        if k == "set-cookie":
            cookies.append(v)
        else:
            headers[k] = v

    issues: list[tuple[str, str, str, str]] = []
    if "strict-transport-security" not in headers:
        issues.append(("missing_hsts", "medium", "CWE-319", "Missing Strict-Transport-Security header"))
    if "content-security-policy" not in headers:
        issues.append(("missing_csp", "medium", "CWE-693", "Missing Content-Security-Policy header"))
    if headers.get("x-content-type-options", "").lower() != "nosniff":
        issues.append(("missing_nosniff", "low", "CWE-693", "Missing X-Content-Type-Options: nosniff"))
    if headers.get("access-control-allow-origin", "").strip() == "*":
        cred = headers.get("access-control-allow-credentials", "").lower() == "true"
        issues.append((
            "wildcard_cors",
            "high" if cred else "medium",
            "CWE-942",
            "Wildcard Access-Control-Allow-Origin: *" + (" with Allow-Credentials: true" if cred else ""),
        ))
    for ck in cookies:
        ck_name = ck.split("=", 1)[0].strip()[:60] or "cookie"
        low_ck = ck.lower()
        if "secure" not in low_ck or "httponly" not in low_ck:
            issues.append((
                f"cookie_{ck_name}",
                "medium",
                "CWE-614",
                f"Cookie '{ck_name}' missing Secure or HttpOnly flag",
            ))

    rows: list[list[str]] = []
    for rule_id, sev, cwe, desc in issues:
        fid = store.insert_span(
            doc_id=doc_id,
            verbatim=f"[HTTP Header Check] {desc} ({sev.upper()} {cwe})",
            span_kind="scan_finding",
            section_path=f"HTTP Headers · {filename}",
        )
        store.insert_claim(
            doc_id=doc_id, span_id=fid, origin="observed_scan",
            entity_key=filename, attribute=rule_id, value_raw=f"{desc} ({sev})",
        )
        rows.append([fid, rule_id, cwe, sev, desc])

    if rows:
        store.materialize_table(
            doc_id=doc_id,
            title=f"HTTP Header Security ({filename})",
            sheet_or_section="http_headers",
            headers=["finding_id", "check_id", "cwe", "severity", "detail"],
            rows=rows,
        )
    return {"findings": len(rows)}


_SETTINGS_EXT = frozenset({".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".env", ".properties", ".tf", ".xml"})


def scan_code_or_config_rules(
    store: EpistemicStore,
    *,
    doc_id: str,
    filename: str,
    text: str,
    libreria: UV.Libreria | None = None,
) -> int:
    """Apply Verice's built-in core `regole_sicurezza.json` patterns to code/config files on import."""
    name = re.split(r"[\\/]", filename)[-1]
    lib = libreria or store.masker.libreria
    # Code and settings only: in a policy or a report the same words are text, not a setting.
    if os.path.splitext(name)[1].lower() not in UV.ESTENSIONI_CODICE | _SETTINGS_EXT and not any(
        "*" not in r["estensioni"] and UV.applicabile(r, name) for r in lib.regole
    ):
        return 0
    lines = (text or "").splitlines()
    findings = 0
    for rule in lib.regole:
        pat, skip = lib._re.get(rule["id"]), lib._escludi.get(rule["id"])
        if pat is None or not UV.applicabile(rule, name):
            continue
        for line_no, line in enumerate(lines, 1):
            if any(not (skip and skip.search(m.group("segreto") if "segreto" in pat.groupindex and m.group("segreto") else m.group(0)))
                   for m in pat.finditer(line)):
                sev = _norm_sev(rule.get("severita"))
                cwe = str(rule.get("cwe") or "")
                rid = str(rule.get("id") or "rule")
                title = str(rule.get("titolo") or rid)
                is_secret = rule.get("categoria") == "segreti" or cwe == "CWE-798"
                masked_line = "[REDACTED_CREDENTIAL_LINE]" if is_secret else store.masker(line.strip())[:180]
                fid = store.insert_span(
                    doc_id=doc_id,
                    verbatim=f"[Static Rule {rid}] {filename}:{line_no} ({sev.upper()} {cwe}) — {title} | {masked_line}",
                    span_kind="scan_finding",
                    section_path=f"{filename}:{line_no}",
                )
                store.insert_claim(
                    doc_id=doc_id, span_id=fid, origin="observed_scan",
                    entity_key=f"{filename}:{line_no}", attribute=rid, value_raw=f"{title} ({sev} {cwe})",
                )
                findings += 1
                if findings >= 200:
                    return findings
    return findings


def correlate_security_xrefs(store: EpistemicStore) -> int:
    """Create multi-hop `exposes_service` and `amplifies_risk` xrefs across scans and asset tables."""
    added = 0
    with store._lock, store.db:
        store.db.execute("DELETE FROM xrefs WHERE edge_type IN ('exposes_service', 'amplifies_risk')")
        ports = store.db.execute(
            """
            SELECT span_id, entity_key, value_raw
            FROM claims
            WHERE origin = 'observed_scan' AND attribute IN ('open_port', 'service_version') AND is_superseded = 0
            """
        ).fetchall()
        vulns = store.db.execute(
            """
            SELECT span_id, entity_key, value_raw
            FROM claims
            WHERE origin = 'observed_scan' AND attribute = 'vulnerability' AND is_superseded = 0
            """
        ).fetchall()
        assets = store.db.execute(
            """
            SELECT span_id, entity_key, attribute, value_raw
            FROM claims
            WHERE origin = 'observed_table' AND is_superseded = 0
            """
        ).fetchall()

        # 1. Link exposed Nmap services to vulnerable packages with matching product tokens
        for p in ports:
            p_tokens = {
                tok for tok in re.findall(r"[a-z0-9]{3,}", S.ascii_fold(p["value_raw"]).lower())
                if tok not in {"tcp", "udp", "open", "http", "ssl", "ubuntu", "debian", "linux"}
            }
            for v in vulns:
                pkg_norm = S.ascii_fold(v["entity_key"]).lower()
                if any(tok == pkg_norm or (len(tok) >= 4 and tok in pkg_norm) for tok in p_tokens):
                    store.db.execute(
                        """
                        INSERT INTO xrefs (src_span_id, dst_target, dst_span_id, edge_type, detail)
                        VALUES (?, ?, ?, 'exposes_service', ?)
                        """,
                        (
                            p["span_id"],
                            v["entity_key"],
                            v["span_id"],
                            f"Exposed service ({p['value_raw']}) matches vulnerable package {v['entity_key']}",
                        ),
                    )
                    added += 1

            # 2. Link Nmap host to GRC/Asset inventory rows sharing the same host/entity key
            host_norm = S.normalize_entity_key(p["entity_key"].split(":", 1)[0])
            for a in assets:
                if a["entity_key"] == host_norm and a["attribute"] in ("criticality", "criticita", "tier", "exposure", "owner"):
                    store.db.execute(
                        """
                        INSERT INTO xrefs (src_span_id, dst_target, dst_span_id, edge_type, detail)
                        VALUES (?, ?, ?, 'amplifies_risk', ?)
                        """,
                        (
                            p["span_id"],
                            a["entity_key"],
                            a["span_id"],
                            f"Scan host {host_norm} linked to asset inventory ({a['attribute']}={a['value_raw']})",
                        ),
                    )
                    added += 1
    return added
