# DiskManager-Hilfe

## Schnellstart

- DiskManager startet mit dem System und sitzt im Infobereich (neben der Uhr).
- Er überwacht die Laufwerke selbst: Er fragt sie alle 5 Minuten ab und meldet, wenn etwas nicht stimmt.
- Klicken Sie auf das Symbol im Infobereich, um den Zustand zu sehen oder das Programmfenster zu öffnen.
- Um ein Laufwerk sofort zu prüfen, klicken Sie auf seiner Karte auf **Komplettprüfung**.

## Was die Farben bedeuten

Das Symbol im Infobereich zeigt den schlechtesten Zustand aller Laufwerke:

- **Grün** — alle Laufwerke sind in Ordnung. Auf der Karte: **Alles gut**.
- **Gelb** — es gibt eine Warnung: Öffnen Sie das Programm und lesen Sie den Grund. Auf der Karte: **Braucht Aufmerksamkeit**.
- **Rot** — ein ernstes Problem: Kopieren Sie wichtige Dateien so schnell wie möglich. Auf der Karte: **Das Laufwerk kann ausfallen**.
- **Schwarz** — das Laufwerk antwortet nicht oder die Verbindung bricht ab: Prüfen Sie zuerst Kabel und Stromversorgung. Auf der Karte: **Problem mit Controller oder Kabel**.
- **Grau** — noch keine Daten: Das Laufwerk wurde gerade angeschlossen oder meldet nichts über sich (zum Beispiel bei manchen USB-Adaptern). Auf der Karte: **Keine Daten**.

## Menü des Symbols im Infobereich

Klicken Sie mit der rechten Maustaste auf das Symbol im Infobereich, um das Menü zu öffnen:

![Menü des Symbols im Infobereich](images/de/tray_menu.png)

- **Zustand** — alle Laufwerke mit farbigen Punkten (die Farben sind oben beschrieben), Modell und Seriennummer. Jedes Laufwerk hat ein eigenes Untermenü: Einhängeprüfung, Diagnose und Datenkopie für genau dieses Laufwerk.
- **Modus: Auto** — zeigt den aktuellen Betriebsmodus; ein Klick wechselt zwischen automatisch und manuell.
- **Alle KI-Berechtigungen widerrufen** — widerruft sofort alles, was Sie der KI erlaubt haben. Der Eintrag zeigt die Anzahl aktiver Berechtigungen; gibt es keine, ist er inaktiv.
- **Anwendung öffnen** — öffnet das Programmfenster.
- **Beenden** — beendet das Programm vollständig; die Laufwerke werden nicht mehr überwacht.

Die übrigen Einträge öffnen die gleichnamigen Bereiche des Programms.

So sieht die Laufwerksliste aus unter **Zustand**:

![Menü des Symbols im Infobereich](images/de/tray_status.png)

## Bereiche des Programms

- **Übersicht** — eine Karte für jedes Laufwerk: ein Urteil in einfachen Worten, der Grund und eine Schaltfläche mit der passenden Aktion. **Details** öffnet SMART-Werte, Diagramme und Prognose. Dort stehen auch die eingehängten Partitionen: Name, Dateisystem, belegter und freier Platz.
- **Prüfverlauf** — alle Prüfungen und Aktionen für alle Laufwerke, mit Filtern. Der Bericht jeder Prüfung lässt sich öffnen, kopieren oder speichern.
- **Diagnose** — einzelne Prüfungen: Selbsttest, Oberfläche, Fehlerprotokoll, Kabel und Anschluss, Prüfung von USB-Sticks auf Fälschung.
- **Wartung** — Freigeben von ungenutztem SSD-Speicher (TRIM), Energiesparen und Lautstärke, Sektorreparatur, Firmware, Neustart eines hängenden Laufwerks. **Laufwerk löschen…** füllt ein Laufwerk vor dem Verkauf mit Nullen: Die Daten lassen sich nicht zurückholen.
- **Datenrettung** — Kopie eines ausfallenden Laufwerks, Suche nach gelöschten Dateien, Wiederherstellung von Partitionen, Prüfung des Dateisystems.
- **Geschwindigkeitstest** — Lese- und Schreibgeschwindigkeit im Vergleich zum üblichen Wert für diesen Laufwerkstyp. **Schnelles Geschwindigkeitsdiagramm…** zeigt in etwa einer Minute die Geschwindigkeit über das ganze Laufwerk und schreibt nichts.
- **Einstellungen** — Sprache, Aussehen, Schriftgröße, Start, Prüfintervall, KI-Zugriff, Komponenten.

## Komplettprüfung

Die Schaltfläche **Komplettprüfung** auf der Laufwerkskarte öffnet die Komplettprüfung. Sie läuft in Schritten: SMART-Zustand, Fehlerprotokoll des Laufwerks, Systemprotokoll, Antwortzeit, kurzer Selbsttest und Prognose. Lange Schritte wählen Sie einzeln aus: Lesen der ganzen Oberfläche, langer Selbsttest, Geschwindigkeitstest, Prüfung des USB-Sticks.

- Die Prüfung lässt sich anhalten, beenden und später fortsetzen, auch nach einem Neustart des Programms.
- Einen einzelnen Schritt starten Sie mit **Nur diesen**.
- Während der Prüfung geht der Computer nicht von selbst in den Ruhezustand.
- Am Ende sehen Sie das Ergebnis: **Laufwerk in Ordnung**, **Es gibt Hinweise**, **Kopieren Sie Ihre wichtigen Daten** oder **Prüfung nicht abgeschlossen**.
- **Bericht speichern** speichert das Ergebnis in einer Datei, der Eintrag bleibt unter **Prüfverlauf**.
- Geschwindigkeit, Latenz und IOPS im Bericht stammen aus einem Test, dessen Name daneben steht. **SEQ1M** bedeutet große Blöcke der Reihe nach, **RND4K** kleine Blöcke an zufälligen Stellen, was immer viel langsamer ist.

## Wann das Programm warnt

In diesen Fällen kommt eine Benachrichtigung:

- **Der Gesamtzustand wurde gelb oder rot.** Die Benachrichtigung kommt im Moment des Wechsels. Solange die Farbe gleich bleibt, wird sie nicht wiederholt, auch wenn ein weiteres Laufwerk auffällt. Das vollständige Bild zeigt immer **Übersicht**.
- **Ein Laufwerk antwortet nicht mehr.** Das Programm hat im Systemprotokoll Verbindungsfehler gefunden oder keine Antwort erhalten. Das Symbol wird schwarz und das Programmfenster öffnet sich.
- **Der mechanische Verschleiß wächst schnell.** Eine Festplatte hat in 24 Stunden mehr als 15-mal die Köpfe geparkt oder angehalten. Wiederholung höchstens alle 6 Stunden. Meist hilft ein sanfterer Modus unter **Energiesparen und Lautstärke**.
- **Eine KI bittet um Erlaubnis** für einen Test oder eine Reparatur (siehe Abschnitt über KI-Assistenten).

Damit es nicht zu viel wird, kommt dieselbe Warnung zu einem Laufwerk höchstens alle 5 Minuten, eine kritische höchstens einmal pro Minute.

**So stellen Sie es ein.** Warnungen zum Laufwerkszustand schaltet **Benachrichtigen, wenn mit einem Laufwerk etwas nicht stimmt** unter **Einstellungen** ein. Meldungen über Controllerfehler und die Art der Zustellung finden Sie dort hinter **Für Fachleute…**.

## Wie Fehler gezählt werden

Das Laufwerk führt eigene Fehlerzähler. Die meisten summieren sich über die gesamte Lebensdauer und werden nie zurückgesetzt. Alte Fehler allein sind deshalb kein Grund zur Sorge.

**Die wichtigste Regel: Alarm löst das Wachstum aus, nicht die Zahl selbst.** Das Programm merkt sich den Zählerstand anhand der Seriennummer. Ist er gewachsen, bleibt die Warnung 7 Tage nach dem letzten Anstieg bestehen. Steht der Zähler 7 Tage still (zum Beispiel weil Sie das Kabel getauscht haben), verschwindet die Warnung von selbst.

- Beim ersten Kontakt mit einem Laufwerk gilt der aktuelle Stand als Ausgangspunkt.
- Ist die Seriennummer unbekannt, lässt sich das Wachstum nicht prüfen, und jede Zahl über null gilt als Problem.
- Instabile Sektoren sind eine Ausnahme: Sie sind keine Vorgeschichte, sondern ein Problem in diesem Moment, und lösen daher immer Alarm aus.
- Auch Schäden am Datenträger selbst (ersetzte und unkorrigierbare Sektoren, Medienfehler) sind eine Ausnahme: Solange das Programm nicht sicher ist, dass die Zahl nicht wächst, ist der Status gelb. Wächst sie nicht, ist der Status grün, und ab 50 erscheint ein Hinweis auf alte Schäden. NVMe-Medienfehler ergeben bei jeder Anzahl Gelb.

| Wert | Gelb | Rot |
|---|---|---|
| Temperatur SATA-Laufwerk | ab 45 °C | ab 65 °C |
| Temperatur NVMe | ab 70 °C | ab 80 °C |
| Ersetzte Sektoren, SATA (wachsend) | ab 1 | ab 50 |
| Instabile Sektoren | — | ab 1 |
| Nicht korrigierbare Lesefehler (wachsend) | — | ab 1 |
| Übertragungsfehler im Laufwerk, End-to-End (wachsend) | — | ab 1 |
| Laufwerk antwortete nicht rechtzeitig (wachsend) | ab 1 | ab 10 |
| Kabelfehler, CRC (wachsend) | ab 1 | nie |
| Abnutzung NVMe | ab 85 % | ab 98 % |
| Abnutzung anderer SSDs | ab 80 % | ab 95 % |
| Reservespeicher NVMe | nahe der Grenze | an oder unter der Grenze |
| Integritätsfehler NVMe (wachsend) | ab 1 | — |
| Eintrag im Fehlerprotokoll des Laufwerks | in den letzten 24 Betriebsstunden | — |
| Selbsttest oder SMART-Gesamturteil | — | nicht bestanden |

Kabelfehler machen ein Laufwerk nie rot: Schuld ist fast immer das Kabel oder der Stecker, nicht das Laufwerk.

## Wie die Prognose entsteht

Die Prognose zeigt das Ausfallrisiko, die erwartete Restzeit und wie sicher die Einschätzung ist. Sie wird nach den Regeln des Programms berechnet, nicht von einer KI.

- Jedes Problem bringt Punkte: ein Wert unter der Herstellergrenze 20, ein wachsender kritischer Zähler 15, ein weniger wichtiger 5. Auch Temperatur, Abnutzung und Betriebsstunden zählen.
- Die Punktsumme ergibt die Stufe: **Gering** — unter 15, **Mittel** — ab 15, **Hoch** — ab 40, **Kritisch** — ab 70.
- Die Liste **Empfindlichkeit** hinter **Für Fachleute…** ändert die Strenge: Bei hoch liegen die Grenzen 10 Punkte niedriger, bei niedrig 10 Punkte höher.
- Das ist eine Wahrscheinlichkeit, keine Garantie. Ein Laufwerk kann ohne Vorwarnung ausfallen, eine Sicherung brauchen Sie deshalb immer.

## Was tun, wenn ein Laufwerk ausfallen kann

1. **Kopieren Sie wichtige Dateien** auf ein anderes Laufwerk oder in die Cloud. Das ist das Wichtigste.
2. Wenn das Laufwerk hängt, klickt oder verschwindet, öffnen Sie **Datenrettung** → **Ganzes Laufwerk kopieren**: Das Kopieren beginnt mit den gesunden Bereichen.
3. **Formatieren und reparieren Sie das Laufwerk nicht**, solange die Daten nicht kopiert sind: Das beschleunigt den Ausfall.
4. Starten Sie den Computer nicht unnötig neu: Das Laufwerk läuft vielleicht nicht wieder an.
5. Wenn Sie unsicher sind, klicken Sie in diesem Bereich auf **Problem melden** und schicken Sie die Datei an eine Fachkraft.

## Unterschied zwischen HDD und SSD

- **HDD** — Festplatte mit rotierenden Scheiben. Langsamer, hörbar, stoßempfindlich, mechanischer Verschleiß. Günstiger bei gleicher Größe.
- **SSD** — Speicher ohne bewegliche Teile. Schneller, lautlos, unempfindlich gegen Erschütterungen, aber nur begrenzt oft beschreibbar.
- **NVMe** — die schnellste Art von SSD, direkt mit der Hauptplatine verbunden.

Das Programm wählt die Prüfungen passend zum Typ: Bei HDDs zählt vor allem die Oberfläche, bei SSDs die verbleibende Lebensdauer.

## Warum über USB manche Angaben fehlen

Viele USB-Adapter **leiten** die Selbstdiagnosedaten des Laufwerks **nicht weiter**, das Programm kann sie dann nicht erhalten.

- Das ist kein Defekt: Das Laufwerk kann völlig gesund sein.
- In der Liste ist so ein Laufwerk meist grau.
- Versuchen Sie einen anderen Adapter oder Anschluss. Für eine genaue Prüfung schließen Sie das Laufwerk im Computer an.
- Das Kopieren von Dateien und die Oberflächenprüfung funktionieren über USB in der Regel.

## USB-Sticks und Speicherkarten

USB-Sticks melden ihren Zustand nicht. Das ist kein Defekt.

- Statt einer Bewertung steht auf der Karte **Keine Selbstdiagnose**; außerdem Name, Bezeichnung, Dateisystem und Speicherplatz.
- Unter **Details** gibt es keine Temperatur, Betriebsstunden, Prognose oder SMART-Werte: ein USB-Stick hat keine.
- **Komplettprüfung** öffnet die Prüfung. Die **USB-Stick-Prüfung** zeigt, ob die echte Kapazität der angegebenen entspricht.
- Das System meldet eventuell, dass auf dem USB-Stick der Platz knapp wird. Das ist normal: Die Testdateien werden nach der Prüfung gelöscht.
- Der Geschwindigkeitstest funktioniert auch für USB-Sticks.
- In der **Komplettprüfung** liest der Geschwindigkeitstest einen USB-Stick oder eine Karte nur: Es wird nichts geschrieben, und er funktioniert auch, wenn die Karte nicht im Dateimanager geöffnet ist. Die Schreibgeschwindigkeit misst der Bereich **Geschwindigkeitstest**.
- Eine Karte **Keine Daten** bedeutet: Das Laufwerk ist angeschlossen, ließ sich aber nicht lesen; Modell und Größe werden angezeigt.
- **Laufwerk löschen…** unter Wartung überschreibt einen USB-Stick oder eine Speicherkarte mit Nullen. Eine Karte hat keine Seriennummer — stattdessen fordert der Assistent auf, den Datenträgernamen (z. B. sdg) aus der Liste links einzugeben.
- Wenn Sie die Karte entnommen oder getauscht haben, öffnen Sie den Assistenten erneut: Vor dem Schreiben prüft das Programm, ob noch dasselbe Medium an dem Platz liegt, und verweigert den Vorgang bei einem Wechsel.
- Die Schaltfläche **Lesegerät und Karte prüfen** in den „Details“ findet heraus, was defekt ist: das Lesegerät, der Kontakt oder das Medium selbst. Die Prüfung liest nur und fragt das Passwort ab.
- Antworten der Prüfung: „Lesegerät antwortet nicht“ — Lesegerät, Kabel und Anschluss prüfen; „keine Karte oder kein Kontakt“ — Karte ganz einstecken; „wird nicht initialisiert“ — Karte erneut einstecken oder anderes Lesegerät verwenden; „wird nicht erkannt“ — die Karte meldet ihre Kapazität nicht; „Medium nicht lesbar“ — nicht formatieren, Daten wiederherstellen; „geprüfte Bereiche lesbar“ — die Schnellprüfung ist bestanden, die ganze Karte prüft aber nur die „Komplettprüfung“. Verlauf und Ergebnis jedes Schritts stehen direkt in den Details.
- Liegt es am Lesegerät selbst, sagt die Prüfung das direkt und zeigt seine Antworten. „Antwortet mit falscher Nummer“ ist ein Fehler des Lesegeräts, nicht der Karte: Die Schaltfläche **Lesegerätefehler umgehen** schaltet das Lesen daran vorbei ein. Das Lesegerät trennt sich für einige Sekunden und kommt zurück; bis zum Neustart sind Karten darin nur lesbar. „Verstummt beim Lesen“ — Anschluss oder Lesegerät wechseln. „Unterschiedlich gelesen“ — mit **Dateien retten** kopieren.
- Das Programm erkennt eine Karte an der Markierung ihres Dateisystems. Wurden früher Fehler gefunden, erscheinen beim Anschließen eine Benachrichtigung und eine Zeile auf der Karte; eine neue fehlerfreie Prüfung hebt die Warnung auf, der Fehlereintrag bleibt aber im Verlauf. Das Formatieren ändert die Markierung — die Karte wird eventuell nicht erkannt; eine per Abbild geklonte Kopie behält dieselbe Markierung.
- Die Karte zeigt außerdem den Hinweis «Diese Karte wurde noch nicht geprüft» für eine neue Karte und warnt mit «Karte oder Lesegerät machen Fehler» bei Lesefehlern oder häufigen USB-Port-Resets im Systemprotokoll.
- In den **Details** der Karte zeigt der Block **Kartenleser** das Lesermodell und seine Schächte — welcher eine Karte enthält und welcher leer ist.
- Die Schaltfläche **Dateien retten** auf der Karte und in den **Details** kopiert Dateien von einer kranken Karte: sie wird nur lesend eingebunden, jede Datei wird zweimal gelesen und verglichen. Hängt der Leser – Pause, abziehen und wieder einstecken; auf einer anderen Karte wird die Fortsetzung abgelehnt. »Beschädigt« heißt, die Datei las sich, aber die Lesevorgänge wichen ab; Unlesbares kommt nicht zurück – dafür wird ein Abbild erstellt.
- Die Schaltfläche **Abbild erstellen** speichert die ganze Speicherkarte in einer Datei auf einem anderen Datenträger: Wählen Sie den Datenträger in der Liste, darauf wird nichts gelöscht. Einen anderen Ordner wählen Sie mit **Abbilddatei…**. Ist die Karte im System geöffnet, bietet das Programm an, sie auszuhängen. Angeschlossene Kartenleser, auch leere, stehen unten in der Übersicht.
- Wurde nicht alles gerettet, klicken Sie im Bericht auf **Im Schonmodus wiederholen**. Er hat drei Optionen: kleine Blöcke (der Leser hängt), mehr Wiederholungen (die Lesevorgänge wichen ab) und den lesbaren Teil behalten (die Datei ist nicht lesbar). Wiederholt werden nur beschädigte und nicht gerettete Dateien.
- Die Schaltfläche **Dateien aus Abbild holen** im Rettungsbericht holt Dateien aus einem bereits erstellten Abbild: zuerst über die Dateisystem-Einträge — so kommen Namen und Ordner zurück, ein Häkchen nimmt auch Gelöschte dazu — und was das Dateisystem vergessen hat, findet PhotoRec nach Inhalt. Das Verfahren „nach Inhalt“ kennt weder Namen noch Ordner: solche Dateien kommen als f0001.jpg an. Nutzen und formatieren Sie die Karte nicht, bevor die Daten gerettet sind — neue Aufnahmen überschreiben die gelöschten. „Beschädigt“ — die Datei ließ sich nicht vollständig lesen oder der Decoder fand eine Beschädigung; solche Dateien werden nicht gelöscht.


## Geplante Sicherungen

DiskManager **erstellt keine** geplanten Sicherungen. Dafür gibt es bewährte Programme:

- **[Déjà Dup](https://wiki.gnome.org/Apps/DejaDup)** — einfaches automatisches Kopieren Ihrer Dateien.
- **[Timeshift](https://github.com/teejee2008/timeshift)** — Systemabbilder, um nach einem misslungenen Update zurückzukehren.

Der Bereich **Datenrettung** ist für einen anderen Fall da: Er rettet Daten von einem Laufwerk, das bereits ausfällt. Prüfen Sie genau, welches Laufwerk als Ziel gewählt ist: Alles darauf wird gelöscht.

## Ein Problem melden

1. Klicken Sie in diesem Bereich auf **Problem melden** und wählen Sie, wo das ZIP-Archiv gespeichert wird.
2. Hängen Sie das Archiv an eine Problemmeldung auf [GitHub](https://github.com/solvikit/diskmanager/issues) an.
3. Es enthält nur technische Angaben: Laufwerkszustand, Prüfverlauf, Prognose und Systemdaten. **Persönliche Dateien sind nicht enthalten**, die Seriennummer ist ausgeblendet, das Modell des Laufwerks aber enthalten.

Bei mehreren Laufwerken enthält das Archiv das ausgewählte, ohne Auswahl das erste der Liste.

## Einfacher Modus und Expertenmodus

- **Einfach** — für alle empfohlen: verständliche Texte und nur sichere Aktionen.
- **Experte** — technische Details und gefährliche Vorgänge.

**So schalten Sie ihn ein:** **Einstellungen** → **Für Fachleute…** → **Erweitert** → **Expertenmodus** → **Einschalten**. Sie müssen den Satz `I KNOW WHAT I AM DOING` eingeben. Ausgeschaltet wird er mit derselben Schaltfläche ohne Bestätigung.

**Was hinzukommt:** die Registerkarten **Abhängigkeiten und Wissensdatenbank** und **MCP-Server**, Dateisystemreparatur, Hardware-Reset des Laufwerks und technische Beschreibungen der Prüfungen.

Unabhängig davon arbeitet der Umschalter für den Betriebsmodus im Menü des Symbols: Im Modus **Auto** beobachtet das Programm nur, gefährliche Aktionen gibt es nur im Modus **Manuell**.

## Einstellungen und Komponenten

- **Sprache und Schriftgröße.** Eine neue Sprache gilt nach einem Neustart des Programms.
- **Prüfintervall.** Von einmal pro Minute bis einmal pro Stunde; 5 Minuten reichen meist.
- **E-Mail-Warnungen…** Das Programm schickt eine E-Mail, wenn ein Laufwerk auszufallen beginnt. E-Mails werden nur gesendet, solange es läuft.
- **Komponenten.** Unten im Bereich sehen Sie, welche Programme fehlen und wozu sie dienen. Mit **Installieren** installieren Sie sie.
- Die Einstellungen liegen in `~/.config/diskmanager/config.ini`, der Verlauf in `~/.local/share/diskmanager/`.

## KI-Assistenten: Verbindung über MCP

Sie können das Programm mit einem KI-Assistenten verbinden, der das MCP-Protokoll unterstützt (zum Beispiel Claude, Cursor oder Windsurf). Er kann dann Laufwerksdaten lesen, sie in einfachen Worten erklären und mit Ihrer Erlaubnis Prüfungen starten. Der Zugriff ist standardmäßig ausgeschaltet.

**So verbinden Sie ihn:**

1. Öffnen Sie im Programm **Einstellungen** → **KI-Zugriff** und schalten Sie **KI-Assistenten die Nutzung des Programms erlauben** ein.
2. Tragen Sie den Server in die MCP-Einstellungen Ihres KI-Assistenten ein:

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

3. Für Claude Code genügt ein Befehl: `claude mcp add diskmanager -- /opt/diskmanager/bin/diskmanager-mcp`
4. Starten Sie den KI-Assistenten neu und fragen Sie: „Welche Laufwerke sind angeschlossen?“

**Was die KI lesen kann:** die Liste der Laufwerke, SMART-Werte, die Prognose, den Prüfverlauf, das Fehlerprotokoll des Laufwerks und die Entwicklung jedes Werts über die Zeit.

**Wichtig zum Datenschutz.** Das Programm selbst sendet keine Laufwerksdaten ins Internet. Der KI-Assistent erhält aber Modelle, Seriennummern und Werte der Laufwerke, und wenn er in der Cloud läuft, gelangen diese Daten zu seinem Anbieter. Wenn Sie das nicht möchten, nutzen Sie eine lokale KI (Abschnitt über Ollama).

## Analyse und Prognose mit KI

Ist der Assistent verbunden, fragen Sie in einfachen Worten. Beispiele:

- „Prüfe den Zustand aller Laufwerke und sage mir, welches ich zuerst ersetzen soll.“
- „Zeige, wie sich die ersetzten Sektoren auf /dev/sda verändert haben, und erkläre, ob das Wachstum schneller wird.“
- „Vergleiche die letzte Oberflächenprüfung mit der vorherigen.“
- „Lies das Fehlerprotokoll: Liegt das Problem am Laufwerk oder am Kabel?“
- „Erstelle aus SSD-Abnutzung und Temperatur eine Prognose für sechs Monate.“
- „Mache einen Plan: Was prüfe ich heute, was in einem Monat?“

**So erhalten Sie eine nützliche Antwort:**

- Lassen Sie das Programm mindestens einige Tage laufen: Trends entstehen aus dem gesammelten Verlauf.
- Bitten Sie die KI, die Werte und Daten zu nennen, auf denen ihr Schluss beruht, und vergleichen Sie sie mit dem Programm.
- Die Prognose einer KI ist eine Meinung. Sie ändert die Bewertung des Programms nicht, und über den Austausch entscheiden Sie.

**Tests und Reparatur auf Bitte der KI.** Drei Punkte unter **KI-Zugriff** erlauben der KI, um Aktionen zu bitten. Alle sind standardmäßig ausgeschaltet:

- **Tests ohne Schreiben: Selbsttest, Oberflächenprüfung** — die Daten ändern sich nicht.
- **Dateisystemreparatur und badblocks-Test** — schreibt auf das Laufwerk, machen Sie vorher eine Kopie.
- **Gefährliche Aktionen: Sektoren überschreiben und Laufwerks-Reset** — ein Teil der Daten kann verloren gehen.

**So läuft es ab:**

1. Die KI bittet, und ein Fenster erscheint: welches Laufwerk, was sie tun will, wie lange und warum.
2. **Erlauben…** fragt nach dem Passwort, mit **Umfang ändern** entfernen Sie Überflüssiges. Das Fenster zu schließen bedeutet ablehnen.
3. Gefährliche Aktionen brauchen ein eigenes Häkchen und die Antwort, ob es eine Kopie der Daten gibt.
4. Nach Ablauf der Zeit kann die KI nichts Neues beginnen, Begonnenes wird aber beendet. **Alle KI-Berechtigungen widerrufen** stoppt auch das.

Auf dem Systemlaufwerk darf die KI nur einen Selbsttest starten. Formatieren, Löschen und Kopieren von Laufwerken sind für die KI nie verfügbar.

## Lokale KI (Ollama)

Eine experimentelle Funktion: Ein Modell auf Ihrem Computer erklärt die Prognose in einfachen Worten. Die Daten gehen nicht ins Netz. **Das Risiko bewerten immer die Regeln des Programms**, der KI-Text hat darauf keinen Einfluss.

1. Installieren Sie Ollama: `curl -fsSL https://ollama.com/install.sh | sh`
2. Laden Sie ein Modell, zum Beispiel: `ollama pull qwen2.5:3b`
3. Öffnen Sie **Einstellungen** → **Für Fachleute…** und schalten Sie **LLM-Ebene aktivieren (Erklärungen und Empfehlungen)** ein.
4. Klicken Sie auf **Verbindung prüfen** und wählen Sie bei Bedarf ein Modell.

- **Modi:** **Nur Erklärungen** oder **Erklärungen + Empfehlungen** (Ratschläge sind eigens gekennzeichnet).
- **Wo es erscheint:** im Block **KI-Erklärung (experimentell)** der Prognose und als Zeile im Bericht der Komplettprüfung.
- Das Modell erhält nur technische Angaben: Laufwerkstyp, Temperatur, gefundene Probleme. Seriennummer und Dateipfade werden nicht übergeben.
- Ist Ollama aus oder antwortet zu langsam, wird der Block einfach nicht angezeigt.
- Kleine Modelle können sich irren und beherrschen manche Sprachen schlechter.

## Tastenkürzel

- **F5** — Zustand der Laufwerke aktualisieren.
- **F1** — Hilfe öffnen.
- **Ctrl + ,** — Einstellungen öffnen.

## Häufige Fragen

**Das Programm sieht ein Laufwerk nicht.** Schließen Sie es neu an. Fehlt es auch in anderen Programmen, liegt das Problem am Kabel, am Anschluss oder am Laufwerk selbst.

**Es wird ein Administratorpasswort verlangt.** Manche Prüfungen brauchen Systemrechte. Wenn Sie abbrechen, startet die Prüfung einfach nicht.

**Viele Fehler, aber das Laufwerk ist grün.** So soll es sein, wenn die Fehler alt sind und nicht mehr zunehmen. Mehr dazu im Abschnitt über die Zähler.

**Wie beende ich das Programm vollständig?** Rechtsklick auf das Symbol im Infobereich → **Beenden**. Wenn Sie nur das Fenster schließen, läuft die Überwachung weiter.

**Kann ich im Terminal arbeiten?** Ja, zum Lesen von Daten: `/opt/diskmanager/bin/diskmanager-cli status`. Alle Befehle zeigt `--help`.

## Für Erfahrene: Techniken auf Victoria-Niveau

- **Oberflächenprüfung** — Lesen des ganzen Laufwerks mit einer Karte der Verzögerungen. Bereiche über 150 ms sind noch lesbar, aber mit Mühe. Die Daten ändern sich nicht. Das Programm merkt sich langsame und unlesbare Stellen, und der Bericht der nächsten Prüfung zeigt, welche geblieben, verschwunden oder neu sind.
- **Langsame Blöcke auffrischen** — ein langsamer Block wird gelesen und mit denselben Daten zurückgeschrieben, das Laufwerk entscheidet selbst, ob es den Sektor ersetzt. Nur für HDDs ohne USB-Adapter. Das Programm hängt die Partitionen selbst aus und danach wieder ein. Nach dem Schreiben liest es die Blöcke erneut, und die Karte zeigt die neue Antwortzeit. Machen Sie vorher eine Kopie: Ein Stromausfall beim Schreiben zerstört den Block.
- **Positioniertest** — Lesen mit Kopfsprüngen. Gleichmäßige 5–15 ms sind bei HDDs normal, eine große Streuung deutet auf verschlissene Mechanik. Die Daten ändern sich nicht.
- **AAM** — eine alte Einstellung „leiser oder schneller“. Laufwerke nach 2010 ignorieren sie meist.
- **HPA und DCO** — versteckter Bereich und werkseitige Größeneinstellung. Nur Anzeige: Das Entfernen kann die Partitionen beschädigen.
- **Laufwerkspasswort (ATA Security)** — nur Anzeige des Zustands: Ein vergessenes Passwort sperrt das Laufwerk für immer.

**Was das Programm bewusst nicht tut:** Es greift nicht direkt auf Controlleranschlüsse zu, ändert keine Diensttabellen der Firmware und schaltet keine Köpfe ab. Dafür braucht es Laborgeräte wie PC-3000.
