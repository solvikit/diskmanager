<p align="center">
  <img src="../resources/diskmanager.svg" width="96" alt="">
</p>

<h1 align="center">DiskManager</h1>

<p align="center"><a href="../README.md">English</a> · <a href="../README.ru.md">Русский</a> · <a href="README.zh-CN.md">简体中文</a> · <a href="README.es.md">Español</a> · <a href="README.pt-BR.md">Português</a> · <b>Deutsch</b> · <a href="README.fr.md">Français</a></p>

<p align="center">
  <a href="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml"><img src="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/solvikit/diskmanager/releases/latest"><img src="https://img.shields.io/github/v/release/solvikit/diskmanager" alt="Release"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-blue" alt="License: GPL-3.0-only"></a>
</p>

> **Wichtig:** DiskManager überwacht den Zustand von Laufwerken. Legen Sie vor jeder Rettungsfunktion eine Sicherung an. Siehe [Risikohinweise](RISK_WARNINGS.md) (englisch).

Ein Desktop-Programm für Linux, das den Zustand Ihrer Laufwerke überwacht und warnt, bevor Daten verloren gehen. Es sitzt im Infobereich, liest SMART mit bewährten Werkzeugen und erklärt die Ergebnisse in einfachen Worten: was los ist, was Sie gefahrlos anklicken können und was nicht.

![Übersicht](screenshots/de/summary.png)

## Funktionen

- **Überwachung im Infobereich** — ein Symbol fasst den Zustand aller Laufwerke zusammen, jedes Laufwerk hat ein eigenes Menü
- **Vollständige Prüfung** — eine Schaltfläche führt alle Schritte aus und liefert ein verständliches Ergebnis samt ausführlichem Bericht
- **Diagnose** — SMART-Selbsttests, Fehlerprotokoll, Kabel und Anschluss, SSD-Verschleiß, Temperatur
- **Oberflächenprüfung** — eine Karte langsamer und unlesbarer Bereiche; der nächste Bericht zeigt, was sich geändert hat
- **Wartung** — TRIM, Dateisystemprüfung, Auffrischen langsamer Blöcke, Löschen des Laufwerks vor dem Verkauf
- **Datenrettung** — geführtes Kopieren defekter Laufwerke mit ddrescue und OpenSuperClone, Erkennen gefälschter USB-Sticks (F3)
- **Geschwindigkeitstest** — Messungen mit fio und ein schnelles Lesediagramm über das ganze Laufwerk
- **E-Mail-Warnungen** — eine Nachricht, wenn ein Laufwerk auszufallen beginnt (solange das Programm läuft)
- **KI-Zugriff (MCP)** — nur mit Ihrer Erlaubnis und zeitlich begrenzt. Formatieren, Löschen und Klonen sind für KI nie verfügbar. Siehe [SECURITY.md](../SECURITY.md) (englisch)
- **15 Sprachen** — in der Oberfläche und in der eingebauten Hilfe

| Diagnose | Wartung | Datenrettung |
|---|---|---|
| ![Diagnose](screenshots/de/diagnostics.png) | ![Wartung](screenshots/de/maintenance.png) | ![Datenrettung](screenshots/de/recovery.png) |
| **Prüfverlauf** | **Geschwindigkeitstest** | **Einstellungen** |
| ![Prüfverlauf](screenshots/de/history.png) | ![Geschwindigkeitstest](screenshots/de/speedtest.png) | ![Einstellungen](screenshots/de/settings.png) |

## Installation

Benötigt Debian 12, Ubuntu 24.04 oder neuer (oder eine darauf basierende Distribution).

1. Laden Sie `diskmanager_<version>_all.deb` aus der [neuesten Version](https://github.com/solvikit/diskmanager/releases/latest) herunter.
2. Doppelklicken Sie auf die Datei – die Installation startet in Ihrer Paketverwaltung.
3. Bestätigen Sie. Das Programm erscheint im Menü und startet mit dem System.

Oder im Terminal, im Download-Ordner:

```bash
sha256sum -c diskmanager_*_all.deb.sha256   # optional: benötigt die .sha256-Datei derselben Version
sudo apt install ./diskmanager_*_all.deb
```

Updates installieren Sie genauso über die alte Version. Entfernen: `sudo apt remove diskmanager`.

**Andere Distributionen:** Unter Arch, Fedora oder NixOS starten Sie das Programm aus dem Quellcode (siehe unten). Beiträge für `PKGBUILD` oder `.spec` sind willkommen.

## Aus dem Quellcode starten

Installieren Sie zuerst die [Systemvoraussetzungen](../CONTRIBUTING.md#running-from-source) (Englisch). CI prüft Ubuntu 24.04 mit Python 3.12; vorausgesetzt wird Python 3.11 oder neuer.

```bash
git clone https://github.com/solvikit/diskmanager.git
cd diskmanager
python3 -m venv venv && venv/bin/pip install -r requirements.txt   # einmalig
venv/bin/python3 main.py
```

Beim Start aus dem Quellcode installieren Sie einmalig das Hilfsprogramm, das SMART liest: `scripts/setup_pkexec_helper_policy.sh`. Das `.deb`-Paket erledigt das selbst.

## Sicherheit

- **Starten Sie das Programm nicht als root.** Es fragt selbst nach dem Administratorpasswort, wenn es nötig ist.
- **Legen Sie eine Sicherung an**, bevor Sie Daten retten oder reparieren.
- **Der automatische Modus liest nur** und schreibt nichts auf die Laufwerke.
- **Gefährliche Vorgänge verlangen mehrere Bestätigungen.**

## Hilfe und Rückmeldung

- [Benutzerhandbuch](../resources/help/de.md) (deutsch)
- Fehler gefunden oder eine Idee? [Issue erstellen](https://github.com/solvikit/diskmanager/issues/new/choose), auf Englisch oder Russisch.
- Sicherheitslücke gefunden? [Vertraulich melden](https://github.com/solvikit/diskmanager/security/advisories/new).
- Weitere Dokumentation, verwendete Werkzeuge und ihre Autoren: [englische README](../README.md).
- Übersetzungsfehler? [Helfen Sie mit](../CONTRIBUTING.md).

## Lizenz

DiskManager ist freie Software unter **GPL-3.0-only** und wird **ohne jede Gewährleistung** bereitgestellt. Volltext in [LICENSE](../LICENSE).
