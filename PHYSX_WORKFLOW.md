# Un branch e un comando

Branch operativo: `experiment/physx-upstream-20261216`.
Dal checkout sul Mac, con `gh` autenticato e la Legion raggiungibile:

```sh
python3 tools/physx/manage.py
```

Il comando aggiorna dalla repository ufficiale, conserva le modifiche tramite merge,
pusha lo stesso branch, attende test/build Windows, abbina il runtime della release
ufficiale esatta e installa nella sola copia `ZludaProton-Experiment`.
Si ferma su modifiche locali tracciate non committate, conflitti, release mancante,
errori di CI, pacchetti incoerenti o Batman aperto. Non risolve conflitti alla cieca.
Le ottimizzazioni derivano da `6203af6`; non includono il successivo riuso dei buffer
argomenti. L'avvio e le prestazioni devono essere verificati sul dispositivo.

Per riutilizzare una build riuscita senza aggiornare o ricompilare:

```sh
python3 tools/physx/manage.py --install-run 49821662831
```

Dopo installazione selezionare **ZludaProton-Experiment** nelle proprietà Steam di
Batman. Il comando stampa il comando di rollback esatto; eseguirlo a gioco chiuso.
Sono supportati `--host deck@IP` e `--key /percorso/chiave`.

Il runtime ZLUDA viene aggiornato; Proton/HIP e la COMGR compatibile rimangono
quelli installati. La verifica COMGR ferma l'installazione se la libreria cambia.
Salvataggi e configurazioni del gioco non vengono modificati. È conservato un
rollback per ogni installazione eseguita: nessun backup viene eliminato automaticamente.
I branch precedenti restano archivio; non vengono usati da questo flusso.
