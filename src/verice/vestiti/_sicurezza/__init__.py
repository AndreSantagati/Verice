"""
Pezzi in comune ai vestiti della categoria Cybersecurity (Vulnerability Scanner, Penetration
Tester). Non è un vestito: il caricatore salta le cartelle che iniziano con «_».

- `nmap.py`: lettura dell'output di nmap;
- `grafo_fatti.py`: asset, fatti, ricevute e relazioni in SQLite, con i segreti nascosti;
- `adattatori_motori.py`: i report di bandit, semgrep, trivy e nmap nella forma comune, e l'unico punto
  che lancia un processo (bandit, semgrep o trivy già installati, solo se l'utente lo chiede);
- `correlatore.py`: catene di rischio, digest per il modello e verifica di quello che cita;
- `sintesi_vincolata.py`: sketch deterministico, micro-slot JSON vincolati sul Valid-Set, retry KV e telemetria.

Niente rete. Solo `adattatori_motori.esegui_comando_sicuro` lancia processi esterni.
"""
