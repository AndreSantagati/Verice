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

Due bracci, `oggi` e `ricollega`, stessa prima risposta, in tre condizioni: solo la fonte giusta; la fonte giusta e 4
clausole simili; 5 clausole simili **senza** la fonte giusta, come quando la ricerca la manca. `ricollega` è **confermato** se:

1. con 5 evidenze dà più giudizi giusti di `oggi`: test dei segni, p < 0,05;
2. almeno l'80% delle segnalazioni nuove è giusto, sia con 1 sia con 5 evidenze: la bozza è un errore e il passaggio è il suo;
3. approva esattamente le stesse bozze di `oggi`, giuste e sbagliate;
4. senza la fonte giusta, aggiunge un allarme al massimo sul 10% delle coppie.

Con meno di 8 segnalazioni nuove con 5 evidenze l'esito è **non conclusivo**: servono altre coppie, non un'altra regola.
Servono almeno 50 coppie con un'etichetta sicura.

Una `contraddetta` su una bozza non riferibile è sempre contata come sbagliata, anche sulla fonte assegnata: quella bozza
può essere vera, e chi legge la vedrebbe segnalata come errore.

Quanto è affidabile la regola, simulata sulle etichette proposte: con i tassi della misura precedente, e supponendo il 3% di
allarmi senza la fonte (tasso mai misurato), viene confermato nell'87% dei casi; con falsi allarmi sul 25% delle coerenti, o
sul 20% delle coppie senza la fonte, nell'1%.

## Cambiamenti dopo la revisione indipendente

Il 2026-12-23, prima di qualunque etichetta e di qualunque misura, una revisione fatta con Antigravity sulla prova
`riferimento_4b` ha mostrato due punti deboli che valevano anche qui. Da lì vengono la metrica più severa sulle non
riferibili, la condizione senza la fonte giusta e il controllo sulle approvazioni. Le coppie non sono cambiate.

La revisione ha anche notato che la bozza nomina il suo documento e ogni evidenza porta il nome del proprio: a volte basta
quello per riconoscere la fonte. Nella prova precedente succedeva in 35 coppie su 190; qui in 5 su 69.

## Ordine

1. `--valida`
2. `--etichetta` (circa 40 minuti, si può interrompere), poi `--rivedi`
3. `--congela`
4. `--misura`, una corsa sola. Se si interrompe, lo stesso comando riprende.

Dopo `--congela` non si toccano `src/verice`, gli script e le etichette. Un esito negativo si pubblica come quello positivo.
