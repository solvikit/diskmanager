<p align="center">
  <img src="../resources/diskmanager.svg" width="96" alt="">
</p>

<h1 align="center">DiskManager</h1>

<p align="center"><a href="../README.md">English</a> · <a href="../README.ru.md">Русский</a> · <a href="README.zh-CN.md">简体中文</a> · <a href="README.es.md">Español</a> · <a href="README.pt-BR.md">Português</a> · <a href="README.de.md">Deutsch</a> · <b>Français</b></p>

<p align="center">
  <a href="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml"><img src="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/solvikit/diskmanager/releases/latest"><img src="https://img.shields.io/github/v/release/solvikit/diskmanager" alt="Release"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-blue" alt="License: GPL-3.0-only"></a>
</p>

> **Important :** DiskManager surveille l’état des disques. Faites toujours une sauvegarde avant d’utiliser une fonction de récupération. Voir les [avertissements sur les risques](RISK_WARNINGS.md) (en anglais).

Une application de bureau pour Linux qui surveille la santé de vos disques et vous prévient avant la perte de données. Elle reste dans la zone de notification, lit SMART avec des outils éprouvés et explique les résultats en termes simples : ce qui se passe, où cliquer sans risque et où ne pas cliquer.

![Aperçu](screenshots/fr/summary.png)

## Fonctionnalités

- **Surveillance discrète** — une icône résume l’état de tous les disques, et chaque disque a son menu
- **Vérification complète** — un seul bouton lance toutes les étapes et donne une conclusion claire et un rapport détaillé
- **Diagnostic** — autotests SMART, journal d’erreurs, câble et port, usure du SSD, température
- **Contrôle de la surface** — une carte des zones lentes et illisibles ; le rapport suivant montre ce qui a changé
- **Maintenance** — TRIM, vérification des systèmes de fichiers, rafraîchissement des blocs lents, effacement du disque avant la vente
- **Récupération de données** — copie guidée des disques défaillants avec ddrescue et OpenSuperClone, détection des fausses clés USB (F3)
- **Test de vitesse** — mesures avec fio et graphique rapide de lecture sur tout le disque
- **Alertes par e-mail** — un message quand un disque commence à lâcher (tant que l’application est ouverte)
- **Accès pour l’IA (MCP)** — uniquement avec votre accord et pour une durée limitée. L’IA ne peut jamais formater, effacer ni cloner un disque. Voir [SECURITY.md](../SECURITY.md) (en anglais)
- **15 langues** — pour l’interface et l’aide intégrée

| Diagnostic | Maintenance | Récupération de données |
|---|---|---|
| ![Diagnostic](screenshots/fr/diagnostics.png) | ![Maintenance](screenshots/fr/maintenance.png) | ![Récupération de données](screenshots/fr/recovery.png) |
| **Historique des contrôles** | **Test de vitesse** | **Paramètres** |
| ![Historique des contrôles](screenshots/fr/history.png) | ![Test de vitesse](screenshots/fr/speedtest.png) | ![Paramètres](screenshots/fr/settings.png) |

## Installation

Nécessite Debian 12, Ubuntu 24.04 ou plus récent (ou une distribution basée sur eux).

1. Téléchargez `diskmanager_<version>_all.deb` depuis la [dernière version](https://github.com/solvikit/diskmanager/releases/latest).
2. Double-cliquez sur le fichier : l’installation s’ouvre dans votre gestionnaire de paquets.
3. Confirmez. L’application apparaît dans le menu et démarre avec le système.

Ou dans un terminal, depuis le dossier de téléchargement :

```bash
sha256sum -c diskmanager_*_all.deb.sha256   # facultatif : nécessite le fichier .sha256 de la même version
sudo apt install ./diskmanager_*_all.deb
```

Les mises à jour s’installent de la même façon, par-dessus l’ancienne version. Pour désinstaller : `sudo apt remove diskmanager`.

**Autres distributions :** sous Arch, Fedora ou NixOS, lancez l’application depuis le code source (ci-dessous). Les contributions `PKGBUILD` ou `.spec` sont les bienvenues.

## Lancer depuis le code source

Installez d’abord les [prérequis système](../CONTRIBUTING.md#running-from-source) (en anglais). La CI vérifie Ubuntu 24.04 avec Python 3.12 ; Python 3.11 ou ultérieur est requis.

```bash
git clone https://github.com/solvikit/diskmanager.git
cd diskmanager
python3 -m venv venv && venv/bin/pip install -r requirements.txt   # une seule fois
venv/bin/python3 main.py
```

Depuis le code source, installez une fois le programme auxiliaire qui lit SMART : `scripts/setup_pkexec_helper_policy.sh`. Le paquet `.deb` s’en charge lui-même.

## Sécurité

- **Ne lancez pas l’application en root.** Elle demande le mot de passe administrateur quand c’est nécessaire.
- **Faites une sauvegarde** avant toute opération de récupération.
- **Le mode automatique ne fait que lire** : il n’écrit rien sur les disques.
- **Les opérations dangereuses demandent plusieurs confirmations.**

## Aide et retours

- [Guide de l’utilisateur](../resources/help/fr.md) (en français)
- Un bug ou une idée ? [Ouvrez un ticket](https://github.com/solvikit/diskmanager/issues/new/choose), en anglais ou en russe.
- Une faille de sécurité ? [Signalez-la en privé](https://github.com/solvikit/diskmanager/security/advisories/new).
- Plus de documentation, outils utilisés et leurs auteurs : [README en anglais](../README.md).
- Une erreur de traduction ? [Aidez-nous à la corriger](../CONTRIBUTING.md).

## Licence

DiskManager est un logiciel libre sous **GPL-3.0-only**, distribué **sans aucune garantie**. Texte complet dans [LICENSE](../LICENSE).
