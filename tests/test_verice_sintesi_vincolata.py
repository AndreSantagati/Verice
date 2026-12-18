"""Fase 2 — Inversione del Controllo & Inferenza Efficiente in vuln_scanner.

Test TDD per:
1. `costruisci_schema_sintesi` (Valid-Set enum, 0 catene, 0 fatti);
2. Retry mirato con prefisso KV invariato byte-per-byte e `fallback_deterministico` (0 allucinazioni);
3. Catene `ipotesi` mai spacciate per confermate nello Sketch deterministico;
4. Estensioni `schema_json` e `logprobs` in `motori.py` (Ollama, OpenAI-compat, fallback HTTP 400 selettivo, confidenza);
5. Mascheramento segreti end-to-end in sintesi e `telemetria_ia`, compatibilità Python 3.11+;
6. Integrazione end-to-end in `vuln_scanner` (`Con IA`, `grafo_sicurezza.json`, propagazione avvisi troncamento).
"""
import ast
import json
import math
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from verice import motori
from verice import vestiti as V
from verice.vestiti._sicurezza import adattatori_motori as AM
from verice.vestiti._sicurezza import correlatore as CO
from verice.vestiti._sicurezza import grafo_fatti as GF
from verice.vestiti._sicurezza import sintesi_vincolata as SV
from verice.vestiti.vuln_scanner import motore_scan as MS
from verice.vestiti.vuln_scanner import plugin as plugin_scanner
from verice.vestiti.vuln_scanner import scanner as SC

OLLAMA = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["qwen2.5-coder:7b"])
LLAMACPP = motori.Motore("openai", "llama.cpp", "http://127.0.0.1:8080", ["qwen2.5-coder-7b"])
GITHUB = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
PAROLA = "ciao-segreta"

APP = f"""import subprocess, yaml
from flask import Flask
app = Flask(__name__)
DB_PASS = "{PAROLA}"
def g(dato):
    eval(dato)
    subprocess.run(dato, shell=True)
TOKEN = "{GITHUB}"
app.run(host="0.0.0.0", port=5000, debug=True)
"""

NMAP_OUT = """Starting Nmap 7.94 ( https://nmap.org )
Nmap scan report for app.esempio.local (10.0.0.5)
PORT     STATE  SERVICE VERSION
5000/tcp open   http    Werkzeug httpd 0.16.0 (Python 3.8)
"""

TRIVY_DATA = {
    "SchemaVersion": 2,
    "ArtifactName": ".",
    "ArtifactType": "filesystem",
    "Results": [
        {
            "Target": "requirements.txt",
            "Class": "lang-pkgs",
            "Type": "pip",
            "Vulnerabilities": [
                {
                    "VulnerabilityID": "CVE-2023-30861",
                    "PkgName": "flask",
                    "InstalledVersion": "0.12",
                    "FixedVersion": "2.3.2",
                    "Severity": "HIGH",
                    "Title": "flask: session cookie disclosure",
                    "CweIDs": ["CWE-539"],
                }
            ],
        }
    ],
}


@pytest.fixture(scope="module")
def libreria():
    return MS.Libreria(MS.carica_regole())


def _costruisci_digest(libreria, *, con_catene=True, ipotesi=False):
    with GF.GrafoFatti() as g:
        sid = g.apri_scansione("prova")
        s = MS.Scansione()
        if con_catene:
            trovati = MS.analizza_elemento(MS.Elemento("app.py", APP, "file", "src/app.py"), libreria, "auto", s)
            rilievi = AM.da_finding(MS.deduplica(trovati)) + AM.importazioni(s.importati)
            rilievi += AM.da_trivy_json(TRIVY_DATA)
            nmap_txt = NMAP_OUT.replace("5000/tcp", "8443/tcp") if ipotesi else NMAP_OUT
            rilievi += AM.da_nmap(nmap_txt)
        else:
            rilievi = [
                GF.Rilievo("file", "solo.py", "verice", "py_eval_exec", "Uso di eval", "alta", "CWE-95",
                           riga=2, estratto="eval(dato)")
            ]
        g.registra(sid, rilievi)
        g.numera(sid)
        CO.correla(g, sid)
        return CO.esporta_digest_per_llm(g, sid)


# ── 1. Schema dinamico dal Valid-Set ─────────────────────────────────────────

def test_schema_sintesi_valid_set_catene_e_casi_limite(libreria):
    # Caso completo: fatti + catene
    d_pieno = _costruisci_digest(libreria, con_catene=True)
    schema = SV.costruisci_schema_sintesi(d_pieno)
    assert schema is not None
    props = schema["properties"]
    assert "sintesi_breve" in props and "priorita" in props and "note_catene" in props
    attesi_tutti = d_pieno["id_fatti_validi"] + d_pieno["id_catene_validi"]
    assert props["priorita"]["items"]["properties"]["id_rif"]["enum"] == attesi_tutti
    assert props["note_catene"]["items"]["properties"]["id_catena"]["enum"] == d_pieno["id_catene_validi"]
    assert schema["additionalProperties"] is False

    # Caso fatti presenti ma 0 catene -> omette note_catene per risparmiare token
    d_senza_catene = _costruisci_digest(libreria, con_catene=False)
    assert d_senza_catene["id_fatti_validi"] and not d_senza_catene["id_catene_validi"]
    schema_sc = SV.costruisci_schema_sintesi(d_senza_catene)
    assert schema_sc is not None
    assert "note_catene" not in schema_sc["properties"]
    assert "note_catene" not in schema_sc["required"]
    assert schema_sc["properties"]["priorita"]["items"]["properties"]["id_rif"]["enum"] == d_senza_catene["id_fatti_validi"]

    # Caso 0 fatti -> schema None e nessuna chiamata LLM
    with GF.GrafoFatti() as g:
        sid = g.apri_scansione("vuoto")
        g.numera(sid)
        d_vuoto = CO.esporta_digest_per_llm(g, sid)
    assert SV.costruisci_schema_sintesi(d_vuoto) is None
    chiamate = []
    ris = SV.esegui_sintesi_vincolata(
        OLLAMA, "qwen2.5-coder:7b", d_vuoto,
        chat=lambda *a, **k: chiamate.append((a, k)) or ("{}", {}),
    )
    assert chiamate == []
    assert ris["telemetria_ia"]["modalita_sintesi"] == "non_necessaria"
    assert ris["telemetria_ia"]["tentativi"] == 0


# ── 2. Retry con prefisso KV invariato + Fallback deterministico ─────────────

def test_retry_prefisso_kv_invariato_su_allucinazione_e_successo_al_secondo_tentativo(libreria):
    d = _costruisci_digest(libreria, con_catene=True)
    chiamate = []
    risposte = [
        (
            json.dumps({
                "sintesi_breve": "Rischio critico per F1 tramite CVE-2099-9999 sulla porta 31337.",
                "priorita": [
                    {"id_rif": "F99", "impatto": "Invenzione totale.", "azione": "Nulla."},
                    {"id_rif": "F1", "impatto": "Esposto su 31337/tcp.", "azione": "Chiudi porta."},
                ],
                "note_catene": [{"id_catena": "C1", "scenario": "Catena reale."}],
            }),
            {"motivo": "stop", "prompt_tokens": 300, "eval_tokens": 90, "durata_ms": 420.0, "tok_s": 21.4,
             "confidenza": {"disponibile": True, "media": 0.85, "minima": 0.62, "token_incerti": 0, "token_totali": 90}},
        ),
        (
            json.dumps({
                "sintesi_breve": "Il progetto presenta rischi gravi (F1) legati a esposizione e codice eseguibile.",
                "priorita": [
                    {"id_rif": "F1", "impatto": "Permette esecuzione o abuso del componente.", "azione": "Rimuovi eval o aggiorna la dipendenza."},
                    {"id_rif": "F1", "impatto": "Duplicato da ignorare.", "azione": "Duplicato."},
                ],
                "note_catene": [{"id_catena": "C1", "scenario": "Il servizio espone codice e dipendenze vulnerabili."}],
            }),
            {"motivo": "stop", "prompt_tokens": 410, "eval_tokens": 80, "durata_ms": 210.0, "tok_s": 38.0,
             "prompt_cache_hit": True,
             "confidenza": {"disponibile": True, "media": 0.91, "minima": 0.72, "token_incerti": 0, "token_totali": 80}},
        ),
    ]

    def finta_chat(motore, modello, messaggi, **kw):
        chiamate.append((list(messaggi), kw))
        return risposte[len(chiamate) - 1]

    ris = SV.esegui_sintesi_vincolata(LLAMACPP, "qwen2.5-coder-7b", d, chat=finta_chat)
    assert len(chiamate) == 2
    # Prefisso KV [system, user_digest] identico byte-per-byte fra tentativo 1 e tentativo 2
    p1 = json.dumps(chiamate[0][0][:2], ensure_ascii=False, sort_keys=True).encode("utf-8")
    p2 = json.dumps(chiamate[1][0][:2], ensure_ascii=False, sort_keys=True).encode("utf-8")
    assert p1 == p2
    assert len(chiamate[1][0]) == 4
    assert chiamate[1][0][2]["role"] == "assistant" and chiamate[1][0][3]["role"] == "user"
    assert "F99" in chiamate[1][0][3]["content"] or "CVE-2099-9999" in chiamate[1][0][3]["content"]
    # Telemetria e output puliti, F1 deduplicato, 0 allucinazioni
    tel = ris["telemetria_ia"]
    assert tel["modalita_sintesi"] == "vincolata"
    assert tel["tentativi"] == 2
    assert tel["prefisso_invariato"] is True
    assert tel["schema_vincolato"] is True
    assert [p["id_rif"] for p in ris["sintesi"]["priorita"]] == ["F1"]
    assert "CVE-2099-9999" not in ris["markdown"] and "F99" not in ris["markdown"] and "31337" not in ris["markdown"]


def test_fallback_deterministico_dopo_due_tentativi_falliti_zero_allucinazioni(libreria):
    d = _costruisci_digest(libreria, con_catene=True)
    chiamate = []

    def sempre_allucinato(motore, modello, messaggi, **kw):
        chiamate.append(messaggi)
        return (
            json.dumps({
                "sintesi_breve": "Critico CVE-2099-9999 su porta 31337 in src/finto.py.",
                "priorita": [
                    {"id_rif": "F99", "impatto": "Inventato.", "azione": "Niente."},
                    {"id_rif": "F1", "impatto": "Sfrutta CVE-2099-9999.", "azione": "Patcha 31337/tcp."},
                ],
                "note_catene": [{"id_catena": "C99", "scenario": "Catena inesistente."}],
            }),
            {"motivo": "stop", "prompt_tokens": 250, "eval_tokens": 60, "durata_ms": 300.0},
        )

    ris = SV.esegui_sintesi_vincolata(OLLAMA, "qwen2.5-coder:7b", d, chat=sempre_allucinato)
    assert len(chiamate) == 2
    assert ris["telemetria_ia"]["modalita_sintesi"] == "fallback_deterministico"
    assert ris["telemetria_ia"]["slot_accettati"] == 0
    assert ris["telemetria_ia"]["slot_scartati"] >= 2
    assert ris["sintesi"] is None
    md = ris["markdown"]
    assert md and "fallback deterministico" in md.lower()
    # Zero allucinazioni nel Markdown finale
    for inventato in ("CVE-2099-9999", "31337", "F99", "C99", "src/finto.py"):
        assert inventato not in md
    # Contiene invece i fatti reali ancorati dal grafo
    assert "[F1]" in md


# ── 3. Catene ipotesi nello Sketch deterministico ────────────────────────────

def test_catena_ipotesi_mai_spacciata_per_confermata_nello_sketch(libreria):
    d = _costruisci_digest(libreria, con_catene=True, ipotesi=True)
    cat_ipotesi = next(c for c in d["catene"] if c["certezza"] == "ipotesi")
    cid = cat_ipotesi["id"]

    def modello_assertivo(motore, modello, messaggi, **kw):
        return (
            json.dumps({
                "sintesi_breve": f"Rischio legato a ({d['id_fatti_validi'][0]}) e ({cid}).",
                "priorita": [{"id_rif": cid, "impatto": "Catena confermata al 100%.", "azione": "Chiudi subito."}],
                "note_catene": [{"id_catena": cid, "scenario": "Collegamento pienamente confermato."}],
            }),
            {"motivo": "stop"},
        )

    ris = SV.esegui_sintesi_vincolata(OLLAMA, "qwen2.5-coder:7b", d, chat=modello_assertivo)
    md = ris["markdown"]
    assert f"[{cid}]" in md
    assert "[ipotesi — da verificare]" in md


# ── 4. Estensioni schema_json e logprobs in motori.py ────────────────────────

def _client_da_risposte(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_motori_ollama_riceve_format_schema_json_e_degrada_logprobs():
    catturati = []

    def handler(req: httpx.Request) -> httpx.Response:
        catturati.append(json.loads(req.content.decode("utf-8")))
        corpo = (
            json.dumps({"message": {"role": "assistant", "content": '{"ok": true}'}, "done": False}) + "\n"
            + json.dumps({"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
                          "prompt_eval_count": 120, "eval_count": 15,
                          "eval_duration": 500_000_000, "total_duration": 800_000_000}) + "\n"
        )
        return httpx.Response(200, text=corpo)

    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    with _client_da_risposte(handler) as c:
        testo, fine = motori.chat_completa(
            OLLAMA, "qwen2.5-coder:7b", [{"role": "user", "content": "x"}],
            client=c, schema_json=schema, logprobs=True,
        )
    assert testo == '{"ok": true}'
    assert catturati[0]["format"] == schema
    assert "logprobs" not in catturati[0]
    assert "confidenza" not in fine
    assert fine["prompt_tokens"] == 120 and fine["eval_tokens"] == 15
    assert fine["durata_ms"] == 800.0 and fine["tok_s"] == 30.0
    assert fine["schema_fallback"] is False


def test_motori_openai_response_format_logprobs_e_confidenza():
    catturati = []

    def handler(req: httpx.Request) -> httpx.Response:
        catturati.append(json.loads(req.content.decode("utf-8")))
        chunk1 = {
            "choices": [{
                "delta": {"content": '{"ok":'},
                "logprobs": {"content": [
                    {"token": '{"', "logprob": math.log(0.95)},
                    {"token": "ok", "logprob": math.log(0.20)},
                ]},
                "finish_reason": None,
            }]
        }
        chunk2 = {
            "choices": [{
                "delta": {"content": " true}"},
                "logprobs": {"content": [
                    {"token": " true", "logprob": math.log(0.30)},
                    {"token": "}", "logprob": math.log(0.90)},
                ]},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 200, "completion_tokens": 4,
                      "prompt_tokens_details": {"cached_tokens": 150}},
            "timings": {"predicted_per_second": 42.5, "cache_n": 150},
        }
        sse = f"data: {json.dumps(chunk1)}\n\ndata: {json.dumps(chunk2)}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, text=sse)

    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    with _client_da_risposte(handler) as c:
        testo, fine = motori.chat_completa(
            LLAMACPP, "qwen2.5-coder-7b", [{"role": "user", "content": "x"}],
            client=c, schema_json=schema, logprobs=True,
        )
    assert testo == '{"ok": true}'
    assert catturati[0]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "verice_slot", "strict": True, "schema": schema},
    }
    assert catturati[0]["logprobs"] is True
    assert fine["schema_fallback"] is False
    assert fine["prompt_tokens"] == 200 and fine["eval_tokens"] == 4
    assert fine["tok_s"] == 42.5 and fine["prompt_cache_hit"] is True
    conf = fine["confidenza"]
    assert conf["disponibile"] is True
    assert conf["minima"] == pytest.approx(0.20, abs=1e-3)
    assert conf["media"] == pytest.approx((0.95 + 0.20 + 0.30 + 0.90) / 4, abs=1e-3)
    assert conf["token_incerti"] == 2


def test_motori_openai_fallback_http_400_solo_su_schema_non_supportato():
    chiamate = []

    def handler_schema_ko(req: httpx.Request) -> httpx.Response:
        corpo = json.loads(req.content.decode("utf-8"))
        chiamate.append(corpo)
        if "response_format" in corpo:
            return httpx.Response(400, json={"error": {"message": "response_format json_schema is not supported by this server"}})
        chunk = {"choices": [{"delta": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 50, "completion_tokens": 5}}
        return httpx.Response(200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    with _client_da_risposte(handler_schema_ko) as c:
        testo, fine = motori.chat_completa(
            LLAMACPP, "qwen2.5-coder-7b", [{"role": "user", "content": "x"}],
            client=c, schema_json=schema, logprobs=True,
        )
    assert testo == '{"ok": true}' and len(chiamate) == 2
    assert "response_format" in chiamate[0] and "response_format" not in chiamate[1]
    assert fine["schema_fallback"] is True
    assert fine["confidenza"] == {"disponibile": False}

    # HTTP 400 per context overflow o modello mancante NON deve attivare fallback schema
    for msg in ("maximum context length exceeded (n_ctx=4096) with response_format", "model 'm' not found"):
        tentativi = []

        def handler_errore_vero(req: httpx.Request, _m=msg) -> httpx.Response:
            tentativi.append(1)
            return httpx.Response(400, json={"error": {"message": _m}})

        with _client_da_risposte(handler_errore_vero) as c:
            with pytest.raises(RuntimeError):
                motori.chat_completa(
                    LLAMACPP, "qwen2.5-coder-7b", [{"role": "user", "content": "x"}],
                    client=c, schema_json=schema,
                )
        assert len(tentativi) == 1


def test_confidenza_bassa_mostra_avviso_sobrio_nel_markdown(libreria):
    d = _costruisci_digest(libreria, con_catene=False)
    fid = d["id_fatti_validi"][0]

    def chat_bassa(motore, modello, messaggi, **kw):
        return (
            json.dumps({
                "sintesi_breve": f"Trovato problema grave ({fid}).",
                "priorita": [{"id_rif": fid, "impatto": "Esecuzione codice.", "azione": "Rimuovi eval."}],
            }),
            {"motivo": "stop", "confidenza": {"disponibile": True, "media": 0.42, "minima": 0.11,
                                              "token_incerti": 4, "token_totali": 12}},
        )

    ris = SV.esegui_sintesi_vincolata(LLAMACPP, "qwen2.5-coder-7b", d, chat=chat_bassa)
    assert ris["telemetria_ia"]["confidenza"]["confidenza_bassa"] is True
    assert "Confidenza modello bassa" in ris["markdown"]


# ── 5. Sicurezza, mascheramento segreti e compatibilità Python 3.11+ ─────────

def test_mascheramento_segreti_nella_sintesi_e_telemetria(libreria):
    d = _costruisci_digest(libreria, con_catene=False)
    fid = d["id_fatti_validi"][0]

    def chat_con_segreto(motore, modello, messaggi, **kw):
        return (
            json.dumps({
                "sintesi_breve": f"Rischio ({fid}) con token {GITHUB}.",
                "priorita": [{"id_rif": fid, "impatto": f"Espone {GITHUB}", "azione": f"Ruota {GITHUB}"}],
            }),
            {"motivo": "stop", "avvisi": [f"nota {GITHUB}"]},
        )

    ris = SV.esegui_sintesi_vincolata(OLLAMA, "qwen2.5-coder:7b", d, chat=chat_con_segreto)
    tutto = json.dumps(ris, ensure_ascii=False)
    assert GITHUB not in tutto and "[nascosto]" in tutto


def test_compatibilita_python_311_fase2():
    radice = Path(AM.__file__).resolve().parents[4]
    for rel in (
        "src/verice/motori.py",
        "src/verice/vestiti/_sicurezza/sintesi_vincolata.py",
        "src/verice/vestiti/vuln_scanner/scanner.py",
    ):
        p = radice / rel
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 11))
    ast.parse(Path(__file__).read_text(encoding="utf-8"), filename=__file__, feature_version=(3, 11))


# ── 6. End-to-end vuln_scanner Con IA ────────────────────────────────────────

def test_vuln_scanner_con_ia_telemetria_sketch_e_avvisi_troncamento(tmp_path, monkeypatch):
    progetto = tmp_path / "progetto"
    (progetto / "src").mkdir(parents=True)
    (progetto / "src" / "app.py").write_text(APP, encoding="utf-8")
    (progetto / "requirements.txt").write_text("flask==0.12\n", encoding="utf-8")
    monkeypatch.setattr(AM.shutil, "which", lambda *a, **k: None)

    chiamate_sintesi = []

    def finta_chat(motore, modello, messaggi, **kw):
        if "revisioni" in (kw.get("schema") or {}).get("properties", {}):
            voci = json.loads(messaggi[1]["content"][3:-3])
            rev = [{"id": v["id"], "che_cosa_e": "codice_eseguito", "stato": "confermato",
                    "impatto": "Rischio reale.", "fix_proposta": "Correggi."} for v in voci]
            return json.dumps({"revisioni": rev}), {"motivo": "stop"}
        chiamate_sintesi.append(kw)
        schema = kw["schema_json"]
        id_primo = schema["properties"]["priorita"]["items"]["properties"]["id_rif"]["enum"][0]
        risposta = {
            "sintesi_breve": f"Intervenire subito su ({id_primo}) per ridurre il rischio.",
            "priorita": [{"id_rif": id_primo, "impatto": "Esecuzione non sicura.", "azione": "Rimuovi eval."}],
        }
        if "note_catene" in schema["properties"]:
            cid = schema["properties"]["note_catene"]["items"]["properties"]["id_catena"]["enum"][0]
            risposta["note_catene"] = [{"id_catena": cid, "scenario": "Cluster grave sullo stesso file."}]
        return json.dumps(risposta), {
            "motivo": "length",
            "avvisi": [motori.AVVISO_PROMPT_TRONCATO, motori.AVVISO_RISPOSTA_TAGLIATA],
            "prompt_tokens": 350, "eval_tokens": 110, "durata_ms": 510.0, "tok_s": 21.5,
            "confidenza": {"disponibile": True, "media": 0.45, "minima": 0.12, "token_incerti": 3, "token_totali": 10},
        }

    monkeypatch.setattr(SC, "chat_completa", finta_chat)
    v = plugin_scanner.inizializza(V.AmbienteApp(tmp_path / "dati", None))
    ctx = SimpleNamespace(conversazione="b" * 32, testo=f"PATH: {progetto}", motore=LLAMACPP,
                          modello="qwen2.5-coder-7b", num_ctx=16384, opzioni={"analisi": "con_ia"}, annullamento=None)
    ev = list(v.esegui(ctx))
    assert ev[-1]["tipo"] == "fine"
    artefatti = {a["nome"]: a["contenuto"] for a in ev[-1]["artefatti"]}
    grafo_json = json.loads(artefatti["grafo_sicurezza.json"])
    assert len(chiamate_sintesi) == 1
    assert 420 <= chiamate_sintesi[0]["max_token"] <= 720
    assert chiamate_sintesi[0]["logprobs"] is True
    tel = grafo_json["telemetria_ia"]
    assert tel["modalita_sintesi"] == "vincolata"
    assert tel["schema_vincolato"] is True
    assert tel["slot_accettati"] >= 1
    assert tel["confidenza"]["confidenza_bassa"] is True
    # Segreti mai presenti né in telemetria_ia né nei report
    for contenuto in (*artefatti.values(), ev[-2]["testo"]):
        assert GITHUB not in contenuto and PAROLA not in contenuto
    # Sketch deterministico + slot ancorati + avviso confidenza bassa nel report Markdown
    md = artefatti["report_vuln_scan.md"]
    assert "[F1]" in md and "Confidenza modello bassa" in md
    # Avvisi di troncamento propagati in ev[-1]["avvisi"]
    assert motori.AVVISO_PROMPT_TRONCATO in ev[-1]["avvisi"]
    assert motori.AVVISO_RISPOSTA_TAGLIATA in ev[-1]["avvisi"]


# ── 7. Fase 3A: budget token dinamico ────────────────────────────────────────

def test_calcola_max_token_sintesi_dinamico_con_e_senza_catene(libreria):
    d_senza = _costruisci_digest(libreria, con_catene=False)
    d_con = _costruisci_digest(libreria, con_catene=True)
    assert not d_senza["id_catene_validi"] and d_con["id_catene_validi"]
    t_senza = SV.calcola_max_token_sintesi(d_senza)
    t_con = SV.calcola_max_token_sintesi(d_con)
    assert 420 <= t_senza <= 520
    assert t_con > t_senza and 520 < t_con <= 720
    # Con 5 fatti e 5 catene il tetto resta contenuto entro 720 token
    d_pieno = {"id_fatti_validi": [f"F{i}" for i in range(1, 10)], "id_catene_validi": [f"C{i}" for i in range(1, 7)]}
    assert 680 <= SV.calcola_max_token_sintesi(d_pieno) <= 720
    d_solo_5_fatti = {"id_fatti_validi": [f"F{i}" for i in range(1, 10)], "id_catene_validi": []}
    assert 420 <= SV.calcola_max_token_sintesi(d_solo_5_fatti) <= 520
