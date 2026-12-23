# Conferma di «ricollega» su coppie nuove

Protocollo di `scripts/conferma_riferimento.py`. Si congela con `--congela`, prima della misura.

## Perché

Nella prova `riferimento_4b` la seconda chiamata «ricollega» ha portato i giudizi giusti di `qwen3.5:4b` da 108 a 148 su
190, con 5 evidenze. Quelle coppie però sono le stesse su cui il difetto era stato scoperto. Qui la stessa correzione,
senza modifiche, si prova su testi mai usati.

## Coppie

69 coppie, una per clausola, così ogni coppia conta da sola: regolamento sulla ciberresilienza (23) e regolamento
sull'intelligenza artificiale (20) in italiano, NIST SP 800-63A-4 (16) e 800-63C-4 (10) in inglese. Le fonti sono
estratti testuali; «[…]» segna un taglio. Vale il testo riportato, anche se la norma è stata poi modificata.

Le bozze le ha scritte Claude, come quelle della prova precedente: stile e tipi di errore si somigliano. Per questo:

- `coppie.json` non contiene etichette;
- le etichette le dà una persona con `--etichetta`, senza vedere quelle proposte, che stanno in `proposte.json`: quel file
  non va aperto prima;
- `--rivedi` mostra una volta sola i casi discordi, e decide la persona. Il numero di concordi alla cieca resta nel rapporto;
- le coppie «non so» restano fuori dal conteggio. Le loro fonti fanno ancora da distrattori.

I distrattori si scelgono come nella prova precedente. Per le bozze non riferibili nessun'altra clausola dell'insieme
contiene la vera fonte: l'elenco è stato controllato da Claude leggendo le coppie.

## Regola

Due bracci, `oggi` e `ricollega`, con 1 e con 5 evidenze, stessa prima risposta. `ricollega` è **confermato** se:

1. con 5 evidenze dà più giudizi giusti di `oggi`: test dei segni, p < 0,05;
2. almeno l'80% delle segnalazioni nuove è giusto e legato al passaggio giusto, sia con 1 sia con 5 evidenze;
3. non approva a torto nessuna bozza in più.

Con meno di 8 segnalazioni nuove con 5 evidenze l'esito è **non conclusivo**: servono altre coppie, non un'altra regola.
Servono almeno 50 coppie con un'etichetta sicura.

Quanto è affidabile la regola, simulata sulle etichette proposte: se `ricollega` si comporta come nella misura precedente
viene confermato nel 98% dei casi; se i falsi allarmi sulle bozze coerenti fossero il 25% invece del 3%, nel 3%.

## Ordine

1. `--valida`
2. `--etichetta` (circa 40 minuti, si può interrompere), poi `--rivedi`
3. `--congela`
4. `--misura`, una corsa sola. Se si interrompe, lo stesso comando riprende.

Dopo `--congela` non si toccano `src/verice`, gli script e le etichette. Un esito negativo si pubblica come quello positivo.
