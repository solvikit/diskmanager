# Guida di DiskManager

## Avvio rapido

- DiskManager si avvia con il sistema e resta nell’area di notifica (accanto all’orologio).
- Controlla i dischi da solo: li interroga ogni 5 minuti e avvisa se qualcosa non va.
- Fai clic sull’icona nell’area di notifica per vedere lo stato o aprire la finestra del programma.
- Per controllare subito un disco, premi **Controllo completo** sulla sua scheda.

## Che cosa significano i colori

L’icona mostra lo stato peggiore tra tutti i dischi:

- **Verde** — tutti i dischi sono a posto. Sulla scheda: **Tutto bene**.
- **Giallo** — c’è un avviso: apri il programma e leggi il motivo. Sulla scheda: **Richiede attenzione**.
- **Rosso** — un problema serio: copia i file importanti il prima possibile. Sulla scheda: **Il disco può guastarsi**.
- **Nero** — il disco non risponde o il collegamento si interrompe: controlla prima cavo e alimentazione. Sulla scheda: **Problema del controller o del cavo**.
- **Grigio** — non ci sono ancora dati: il disco è stato appena collegato o non comunica il suo stato (per esempio con alcuni adattatori USB). Sulla scheda: **Nessun dato**.

## Menu dell’icona nell’area di notifica

Fare clic con il tasto destro sull’icona nell’area di notifica per aprire il menu:

![Menu dell’icona nell’area di notifica](images/it/tray_menu.png)

- **Stato** — tutti i dischi con punti colorati (i colori sono descritti sopra), modello e numero di serie. Ogni disco ha un proprio sottomenu: verifica del montaggio, diagnostica e copia dei dati di quel disco.
- **Modalità: Auto** — mostra la modalità operativa attuale; un clic passa da automatica a manuale e viceversa.
- **Revoca tutte le autorizzazioni dell’IA** — annulla subito tutto ciò che è stato consentito all’IA. La voce mostra il numero di autorizzazioni attive; se non ce ne sono, è inattiva.
- **Apri l’applicazione** — apre la finestra del programma.
- **Esci** — chiude completamente il programma; il monitoraggio dei dischi si interrompe.

Le altre voci aprono le sezioni del programma con lo stesso nome.

Ecco l’elenco dei dischi in **Stato**:

![Menu dell’icona nell’area di notifica](images/it/tray_status.png)

## Sezioni del programma

- **Panoramica** — una scheda per ogni disco: il verdetto in parole semplici, il motivo e un pulsante con l’azione giusta. **Dettagli** apre i valori SMART, i grafici e la previsione. Mostra anche le partizioni montate: nome, file system, spazio occupato e libero.
- **Cronologia dei controlli** — tutti i controlli e le azioni per tutti i dischi, con filtri. Il rapporto di ogni controllo si può aprire, copiare o salvare.
- **Diagnostica** — controlli separati: autotest, superficie, registro errori, cavo e porta, riconoscimento delle chiavette contraffatte.
- **Manutenzione** — liberazione dello spazio inutilizzato dell’SSD (TRIM), risparmio energetico e rumore, riparazione dei settori, firmware, riavvio di un disco bloccato. Il pulsante **Cancella disco…** riempie il disco di zeri prima della vendita: i dati non si potranno recuperare.
- **Recupero dati** — copia di un disco che si sta guastando, ricerca di file eliminati, recupero delle partizioni, controllo del file system.
- **Test di velocità** — velocità di lettura e scrittura confrontata con la norma per quel tipo di disco. **Grafico rapido della velocità…** mostra in circa un minuto la velocità su tutto il disco e non scrive nulla.
- **Impostazioni** — lingua, aspetto, dimensione del carattere, avvio, frequenza dei controlli, accesso dell’IA, componenti.

## Controllo completo

Il pulsante **Controllo completo** sulla scheda apre il controllo completo. Procede a passi: stato SMART, registro errori del disco, registro di sistema, tempo di risposta, autotest breve e previsione. I passi lunghi si scelgono a parte: lettura di tutta la superficie, autotest lungo, test di velocità, controllo della chiavetta.

- Il controllo si può mettere in pausa, fermare e riprendere più tardi, anche dopo aver riavviato il programma.
- Un singolo passo si può avviare da solo con il pulsante **Solo questo**.
- Durante il controllo il computer non va in sospensione da solo.
- Alla fine vedi il risultato: **Disco in buono stato**, **Ci sono osservazioni**, **Copi i dati importanti** o **Controllo non completato**.
- **Salva il rapporto** salva il risultato in un file e la voce resta in **Cronologia dei controlli**.
- Velocità, latenza e IOPS nel rapporto vengono da un solo test, il cui nome è indicato accanto. **SEQ1M** sono blocchi grandi in sequenza, **RND4K** blocchi piccoli a caso, sempre molto più lenti.

## Quando il programma avvisa

La notifica arriva in questi casi:

- **Lo stato generale è diventato giallo o rosso.** La notifica arriva al momento del cambiamento. Finché il colore non cambia non viene ripetuta, anche se un altro disco presenta un’osservazione. Il quadro completo è sempre in **Panoramica**.
- **Un disco non risponde più.** Il programma ha trovato errori di collegamento nel registro di sistema o non ha ricevuto risposta. L’icona diventa nera e si apre la finestra del programma.
- **L’usura meccanica cresce in fretta.** Un disco rigido ha parcheggiato le testine o si è fermato più di 15 volte in 24 ore. Si ripete al massimo ogni 6 ore. Di solito aiuta una modalità più dolce in **Risparmio energetico e rumore**.
- **Un’IA chiede il permesso** per un test o una riparazione (vedi la sezione sugli assistenti IA).

Per non disturbare, lo stesso avviso su un disco arriva al massimo una volta ogni 5 minuti e uno critico al massimo una volta al minuto.

**Come impostarlo.** Gli avvisi sullo stato dei dischi si attivano con **Avvisa se un disco ha un problema** in **Impostazioni**. Le notifiche sugli errori del controller e il modo di consegna sono nello stesso posto, dietro il pulsante **Per specialisti…**.

## Come si contano gli errori

Il disco tiene i propri contatori di errori. La maggior parte si accumula per tutta la vita del disco e non si azzera mai, quindi i vecchi errori da soli non sono motivo di allarme.

**La regola principale: preoccupa la crescita, non il numero.** Il programma ricorda il valore del contatore in base al numero di serie del disco. Se è cresciuto, l’avviso resta per 7 giorni dopo l’ultima crescita. Se il contatore è fermo da 7 giorni (per esempio hai cambiato il cavo), l’avviso sparisce da solo.

- La prima volta che il programma vede un disco, il numero attuale vale come punto di partenza.
- Se il numero di serie è sconosciuto, la crescita non si può verificare e ogni numero diverso da zero è considerato un problema.
- I settori instabili sono un’eccezione: non sono storia accumulata ma un problema attuale, quindi danno sempre l’allarme.
- Anche i danni al disco stesso (settori sostituiti e incorreggibili, errori del supporto) sono un’eccezione: finché il programma non ha verificato che il numero non cresce, lo stato è giallo. Se non cresce, lo stato è verde, e da 50 in su compare una nota sui danni vecchi. Gli errori del supporto NVMe danno giallo con qualsiasi numero.

| Valore | Giallo | Rosso |
|---|---|---|
| Temperatura disco SATA | da 45 °C | da 65 °C |
| Temperatura NVMe | da 70 °C | da 80 °C |
| Settori sostituiti, SATA (in crescita) | da 1 | da 50 |
| Settori instabili | — | da 1 |
| Errori di lettura non correggibili (in crescita) | — | da 1 |
| Errori di trasferimento interni al disco, End-to-End (in crescita) | — | da 1 |
| Il disco non ha risposto in tempo (in crescita) | da 1 | da 10 |
| Errori del cavo, CRC (in crescita) | da 1 | mai |
| Usura NVMe | da 85 % | da 98 % |
| Usura di altri SSD | da 80 % | da 95 % |
| Memoria di riserva NVMe | vicino al limite | al limite o sotto |
| Errori di integrità NVMe (in crescita) | da 1 | — |
| Voce nel registro errori del disco | nelle ultime 24 ore di funzionamento | — |
| Autotest o giudizio generale SMART | — | non superati |

Gli errori del cavo non rendono mai rosso un disco: quasi sempre la colpa è del cavo o del connettore, non del disco.

## Come nasce la previsione

La previsione mostra il rischio di guasto, la durata attesa e quanto è sicura la stima. La calcolano le regole del programma, non un’IA.

- Ogni problema aggiunge punti: un valore sotto il limite del produttore 20, un contatore critico in crescita 15, uno meno importante 5. Contano anche temperatura, usura e ore di funzionamento.
- La somma dà il livello: **Basso** — meno di 15, **Medio** — da 15, **Alto** — da 40, **Critico** — da 70.
- L’elenco **Sensibilità**, dietro il pulsante **Per specialisti…**, cambia la severità: con alta i limiti scendono di 10 punti, con bassa salgono di 10.
- È una probabilità, non una garanzia. Un disco può guastarsi senza preavviso, quindi una copia di sicurezza serve sempre.

## Che cosa fare se un disco può guastarsi

1. **Copia i file importanti** su un altro disco o nel cloud. È la cosa più importante.
2. Se il disco si blocca, fa clic o sparisce, apri **Recupero dati** → **Copiare l’intero disco**: la copia inizia dalle zone sane.
3. **Non formattare e non riparare il disco** finché i dati non sono copiati: accelera il guasto.
4. Non riavviare il computer senza necessità: il disco potrebbe non ripartire.
5. Se hai dubbi, premi **Segnala un problema** in questa sezione e invia il file a uno specialista.

## Differenza tra HDD e SSD

- **HDD** — disco rigido con piatti rotanti. Più lento, rumoroso, teme gli urti, si usura meccanicamente. Più economico a parità di capacità.
- **SSD** — memoria senza parti mobili. Più veloce, silenzioso, non teme le scosse, ma ha un numero limitato di scritture.
- **NVMe** — il tipo di SSD più veloce, collegato direttamente alla scheda madre.

Il programma sceglie i controlli in base al tipo: per un HDD conta di più la superficie, per un SSD la vita residua.

## Perché via USB mancano alcune informazioni

Molti adattatori USB **non trasmettono** i dati di autodiagnosi del disco e il programma non può ottenerli.

- Non è un guasto: il disco può essere del tutto sano.
- Nell’elenco un disco così è di solito grigio.
- Prova un altro adattatore o un’altra porta; per un controllo preciso collega il disco dentro il computer.
- La copia dei file e il controllo della superficie di solito funzionano via USB.

## Chiavette USB e schede di memoria

Le chiavette non comunicano il proprio stato di salute. Non è un guasto.

- Al posto del giudizio la scheda riporta **Nessuna autodiagnosi**; mostra anche nome, etichetta, file system e spazio.
- In **Dettagli** non ci sono temperatura, ore di lavoro, previsione né valori SMART: una chiavetta non li ha.
- **Controllo completo** apre il controllo. Il **Controllo della chiavetta** mostra se la capacità reale corrisponde a quella dichiarata.
- Il sistema può avvisare che lo spazio sulla chiavetta sta finendo. È normale: i file di prova vengono eliminati dopo il controllo.
- Il test di velocità funziona con le chiavette.
- In **Controllo completo** il test di velocità di una chiavetta o scheda la legge soltanto: non scrive nulla e funziona anche se la scheda non è aperta nel gestore file. La velocità di scrittura si misura nella sezione **Test di velocità**.
- Una scheda **Nessun dato** significa che il disco è collegato ma non è stato possibile leggerlo: si vedono modello e dimensione.
- **Cancella disco…** in Manutenzione riempie una chiavetta o una scheda di zeri. Una scheda non ha numero di serie — la procedura guidata chiede invece di digitare il nome del disco (ad es. sdg) dall'elenco a sinistra.
- Se hai rimosso o cambiato la scheda, riapri la procedura guidata: prima di scrivere, il programma verifica che lo stesso supporto sia ancora al suo posto e rifiuta in caso di sostituzione.
- Il pulsante **Controlla lettore e scheda** in «Dettagli» capisce cosa non va: il lettore, il contatto o il supporto stesso. Il controllo legge soltanto e chiede la password.
- Risposte del controllo: «il lettore non risponde» — controllare lettore, cavo e porta; «nessuna scheda o nessun contatto» — inserire la scheda fino in fondo; «non si inizializza» — reinserirla o provare un altro lettore; «non riconosciuta» — la scheda non comunica la sua capacità; «supporto non leggibile» — non formattarlo, recuperare i dati; «aree controllate leggibili» — il controllo rapido è superato, ma solo «Controllo completo» esamina tutta la scheda. L’avanzamento e l’esito di ogni passo si vedono nei dettagli.
- Se la colpa è del lettore stesso, il controllo lo dice e mostra le sue risposte. «Risponde con un numero sbagliato» è un difetto del lettore, non della scheda: il pulsante **Aggira l’errore del lettore** attiva la lettura nonostante il difetto. Il lettore si scollega per alcuni secondi e torna; fino al riavvio le schede al suo interno sono di sola lettura. «Smette di rispondere»: cambiare porta o lettore. «Letto in modo diverso»: copiare con **Salva i file**.
- Il programma riconosce una scheda dalla marcatura del suo file system. Se in passato sono stati trovati errori, al collegamento compaiono una notifica e una riga sulla scheda; una nuova verifica senza errori toglie l'avviso, ma la registrazione dell'errore resta nella cronologia. La formattazione cambia la marcatura — la scheda può non essere riconosciuta; una copia clonata per immagine conserva la stessa marcatura.
- La scheda mostra inoltre «Questa scheda non è stata ancora verificata» per una scheda nuova e avverte «La scheda o il lettore hanno problemi» in caso di errori di lettura o frequenti reset della porta USB nel registro di sistema.
- Nei **Dettagli** della scheda, il blocco **Lettore di schede** mostra il modello del lettore e i suoi slot: quale contiene una scheda e quale è vuoto.
- Il pulsante **Salva i file** sulla scheda e nei **Dettagli** copia i file da una scheda malata: viene montata in sola lettura, ogni file è letto due volte e confrontato. Se il lettore si blocca — pausa, scollegalo e ricollegalo; su un'altra scheda il proseguimento viene rifiutato. «Danneggiato» significa che il file è stato letto ma le letture non coincidono; l'illeggibile non si recupera — per quello si crea un'immagine.
- Il pulsante **Crea immagine** salva l’intera scheda di memoria in un unico file su un altro disco: scegliere il disco nell’elenco, non vi si cancella nulla. Con **File immagine…** si sceglie un’altra cartella. Se la scheda è aperta nel sistema, il programma propone di smontarla. I lettori collegati, anche vuoti, sono elencati in fondo al riepilogo.
- Se non è stato salvato tutto, premete **Riprova in modalità delicata** nel rapporto. Ha tre opzioni: blocchi piccoli (il lettore si blocca), più riletture (letture divergenti) e conservare la parte leggibile (il file non si legge). Vengono riprovati solo i file danneggiati e non salvati.
- Il pulsante **Estrai file dall'immagine** nel rapporto di salvataggio estrae i file da un'immagine già creata: prima tramite i record del filesystem — così tornano nomi e cartelle, una casella aggiunge anche gli eliminati — e ciò che il filesystem ha dimenticato lo trova PhotoRec per contenuto. Il metodo «per contenuto» non conosce né nomi né cartelle: quei file arrivano come f0001.jpg. Finché i dati non sono salvati, non usare la scheda e non formattarla — i nuovi scatti sovrascrivono quelli eliminati. «Danneggiato» — il file non è stato letto interamente o il decodificatore ha trovato corruzione; tali file non vengono eliminati.


## Copie di sicurezza pianificate

DiskManager **non fa** copie di sicurezza pianificate. Per questo ci sono programmi collaudati:

- **[Déjà Dup](https://wiki.gnome.org/Apps/DejaDup)** — copia automatica e semplice dei tuoi file.
- **[Timeshift](https://github.com/teejee2008/timeshift)** — istantanee del sistema per tornare indietro dopo un aggiornamento sbagliato.

La sezione **Recupero dati** serve per un altro caso: salva i dati da un disco che si sta già guastando. Controlla bene quale disco è scelto come destinazione: tutto il suo contenuto verrà cancellato.

## Segnalare un problema

1. Premi **Segnala un problema** in questa sezione e scegli dove salvare l’archivio ZIP.
2. Allega l’archivio a una segnalazione su [GitHub](https://github.com/solvikit/diskmanager/issues).
3. Contiene solo informazioni tecniche: stato del disco, cronologia, previsione e dati del sistema. **Non ci sono file personali**, e il numero di serie è nascosto, ma il modello del disco è indicato.

Se i dischi sono più di uno, l’archivio riguarda quello selezionato, oppure il primo dell’elenco se nessuno è selezionato.

## Modalità semplice ed esperto

- **Semplice** — consigliata a tutti: testi chiari e solo azioni sicure.
- **Esperto** — dettagli tecnici e operazioni pericolose.

**Come attivarla:** **Impostazioni** → **Per specialisti…** → **Avanzate** → **Modalità esperto** → **Attiva**. Dovrai scrivere la frase `I KNOW WHAT I AM DOING`. Si disattiva con lo stesso pulsante, senza conferma.

**Che cosa compare:** le schede **Dipendenze e base di conoscenza** e **Server MCP**, la riparazione del file system, il reset hardware del disco e le descrizioni tecniche dei controlli.

Funziona a parte il selettore della modalità operativa nel menu dell’icona: in modalità **Auto** il programma osserva soltanto, le azioni pericolose sono disponibili solo in modalità **Manuale**.

## Impostazioni e componenti

- **Lingua e dimensione del carattere.** La nuova lingua vale dopo il riavvio del programma.
- **Frequenza dei controlli.** Da una volta al minuto a una volta all’ora; di solito bastano 5 minuti.
- **Avvisi via e-mail…** Il programma invia un’e-mail quando un disco comincia a guastarsi. Le e-mail partono solo mentre è in esecuzione.
- **Componenti.** In fondo alla sezione vedi quali programmi mancano e a che cosa servono. Si installano con il pulsante **Installa**.
- Le impostazioni sono in `~/.config/diskmanager/config.ini`, la cronologia in `~/.local/share/diskmanager/`.

## Assistenti IA: collegamento tramite MCP

Puoi collegare il programma a un assistente IA che supporta il protocollo MCP (per esempio Claude, Cursor o Windsurf). Potrà leggere i dati dei dischi, spiegarli in parole semplici e, con il tuo permesso, avviare controlli. L’accesso è disattivato per impostazione predefinita.

**Come collegarlo:**

1. Nel programma apri **Impostazioni** → **Accesso dell’IA** e attiva **Consenti agli assistenti IA di usare il programma**.
2. Aggiungi il server alle impostazioni MCP del tuo assistente IA:

```
{
  "mcpServers": {
    "diskmanager": {
      "command": "/opt/diskmanager/bin/diskmanager-mcp",
      "args": ["--transport", "stdio"]
    }
  }
}
```

3. Per Claude Code basta un comando: `claude mcp add diskmanager -- /opt/diskmanager/bin/diskmanager-mcp`
4. Riavvia l’assistente IA e chiedi: «Quali dischi sono collegati?»

**Che cosa può leggere l’IA:** l’elenco dei dischi, i valori SMART, la previsione, la cronologia dei controlli, il registro errori del disco e l’andamento di ogni valore nel tempo.

**Importante per la privacy.** Il programma da solo non invia i dati dei dischi su Internet. Ma l’assistente IA riceve modelli, numeri di serie e valori dei dischi e, se lavora nel cloud, questi dati arrivano al suo proprietario. Se non ti va bene, usa un’IA locale (sezione su Ollama).

## Analisi e previsioni con l’IA

Quando l’assistente è collegato, chiedi con parole normali. Esempi:

- «Controlla lo stato di tutti i dischi e dimmi quale sostituire per primo».
- «Mostra come sono cambiati i settori sostituiti su /dev/sda e spiega se la crescita accelera».
- «Confronta l’ultimo controllo della superficie con il precedente».
- «Leggi il registro errori: il problema è nel disco o nel cavo?»
- «Fai una previsione a sei mesi in base all’usura dell’SSD e alla temperatura».
- «Fai un piano: che cosa controllare oggi e che cosa tra un mese».

**Come ottenere una risposta utile:**

- Lascia lavorare il programma almeno qualche giorno: gli andamenti nascono dalla cronologia raccolta.
- Chiedi all’IA di indicare i valori e le date su cui si basa e confrontali con il programma.
- La previsione dell’IA è un’opinione. Non cambia la valutazione del programma e la decisione di sostituire un disco resta tua.

**Test e riparazioni su richiesta dell’IA.** Tre voci in **Accesso dell’IA** permettono all’IA di chiedere azioni. Sono tutte disattivate per impostazione predefinita:

- **Test senza scrittura: autotest, controllo della superficie** — i dati non cambiano.
- **Riparazione del file system e test badblocks** — scrive sul disco, quindi fai prima una copia.
- **Azioni pericolose: riscrittura di settori e ripristino del disco** — una parte dei dati può andare persa.

**Come funziona:**

1. L’IA chiede e compare una finestra: quale disco, che cosa vuole fare, per quanto tempo e perché.
2. **Consenti…** chiede la password, **Cambia l’estensione** permette di togliere il superfluo. Chiudere la finestra significa rifiutare.
3. Per le azioni pericolose servono una casella a parte e la risposta se esiste una copia dei dati.
4. Allo scadere del tempo l’IA non può iniziare nulla di nuovo, ma ciò che ha avviato viene completato. **Revoca tutte le autorizzazioni dell’IA** ferma anche questo.

Sul disco di sistema l’IA può fare solo l’autotest. Formattare, cancellare e copiare dischi non è mai disponibile per l’IA.

## IA locale (Ollama)

Funzione sperimentale: un modello sul tuo computer spiega la previsione in parole semplici. I dati non vanno in rete. **Il rischio è sempre valutato dalle regole del programma**, il testo dell’IA non lo influenza.

1. Installa Ollama: `curl -fsSL https://ollama.com/install.sh | sh`
2. Scarica un modello, per esempio: `ollama pull qwen2.5:3b`
3. Apri **Impostazioni** → **Per specialisti…** e attiva **Attiva il livello LLM (spiegazioni e consigli)**.
4. Premi **Controlla il collegamento** e, se vuoi, scegli un modello.

- **Modalità:** **Solo spiegazioni** oppure **Spiegazioni + consigli** (i consigli sono segnalati a parte).
- **Dove si vede:** nel blocco **Spiegazione dell’IA (sperimentale)** della previsione e in una riga del rapporto del controllo completo.
- Il modello riceve solo dati tecnici: tipo di disco, temperatura, problemi trovati. Numero di serie e percorsi dei file non vengono passati.
- Se Ollama è spento o risponde lentamente, il blocco semplicemente non compare.
- I modelli piccoli possono sbagliare e conoscere meno bene alcune lingue.

## Scorciatoie da tastiera

- **F5** — aggiorna lo stato dei dischi.
- **F1** — apri la guida.
- **Ctrl + ,** — apri le impostazioni.

## Domande frequenti

**Il programma non vede un disco.** Ricollegalo. Se manca anche negli altri programmi, il problema è nel cavo, nella porta o nel disco stesso.

**Viene chiesta la password di amministratore.** Alcuni controlli richiedono i diritti di sistema. Se annulli, il controllo semplicemente non parte.

**Gli errori sono tanti, ma il disco è verde.** È corretto se gli errori sono vecchi e non crescono più. Vedi la sezione sui contatori.

**Come chiudere del tutto il programma.** Clic destro sull’icona nell’area di notifica → **Esci**. Se chiudi solo la finestra, il controllo continua a funzionare.

**Si può lavorare dal terminale?** Sì, per leggere i dati: `/opt/diskmanager/bin/diskmanager-cli status`. Tutti i comandi si vedono con `--help`.

## Per esperti: tecniche al livello di Victoria

- **Controllo della superficie** — lettura di tutto il disco con una mappa dei ritardi. Le zone oltre 150 ms si leggono ancora, ma a fatica. I dati non cambiano. Il programma ricorda i punti lenti e illeggibili e il rapporto del controllo successivo mostra quali sono rimasti, scomparsi o comparsi.
- **Rinfrescare i blocchi lenti** — un blocco lento viene letto e riscritto con gli stessi dati e il disco decide da solo se sostituire il settore. Solo per HDD senza adattatore USB. Il programma smonta da solo le partizioni e poi le rimonta. Dopo la scrittura rilegge i blocchi e la mappa mostra il nuovo tempo di risposta. Fai prima una copia: un’interruzione di corrente durante la scrittura distrugge il blocco.
- **Test di posizionamento** — letture con salti delle testine. Da 5 a 15 ms costanti sono normali per un HDD; una grande dispersione indica usura meccanica. I dati non cambiano.
- **AAM** — una vecchia impostazione «più silenzioso o più veloce». I dischi successivi al 2010 di solito la ignorano.
- **HPA e DCO** — area nascosta e impostazione di capacità di fabbrica. Solo visualizzazione: rimuoverle può danneggiare le partizioni.
- **Password del disco (ATA Security)** — si vede solo lo stato: una password dimenticata blocca il disco per sempre.

**Che cosa il programma non fa di proposito:** non lavora direttamente con le porte del controller, non modifica le tabelle di servizio del firmware e non disattiva le testine. Per questo servono apparecchi da laboratorio come PC-3000.
