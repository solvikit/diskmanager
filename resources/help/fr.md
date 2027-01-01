# Aide de DiskManager

## Démarrage rapide

- DiskManager démarre avec le système et se trouve dans la zone de notification (près de l’horloge).
- Il surveille les disques tout seul : il les interroge toutes les 5 minutes et vous prévient si quelque chose ne va pas.
- Cliquez sur l’icône de la zone de notification pour voir l’état ou ouvrir la fenêtre du programme.
- Pour contrôler un disque tout de suite, cliquez sur **Contrôle complet** sur sa carte.

## Signification des couleurs

L’icône affiche le pire état parmi tous les disques :

- **Vert** — tous les disques vont bien. Sur la carte : **Tout va bien**.
- **Jaune** — il y a un avertissement : ouvrez le programme et lisez la raison. Sur la carte : **Demande de l’attention**.
- **Rouge** — un problème grave : copiez vos fichiers importants au plus vite. Sur la carte : **Le disque peut tomber en panne**.
- **Noir** — le disque ne répond pas ou la liaison se coupe : vérifiez d’abord le câble et l’alimentation. Sur la carte : **Problème de contrôleur ou de câble**.
- **Gris** — pas encore de données : le disque vient d’être branché ou ne communique pas son état (par exemple avec certains adaptateurs USB). Sur la carte : **Aucune donnée**.

## Menu de l’icône de la zone de notification

Faites un clic droit sur l’icône de la zone de notification pour ouvrir le menu :

![Menu de l’icône de la zone de notification](images/fr/tray_menu.png)

- **État** — tous les disques avec des points de couleur (les couleurs sont décrites plus haut), le modèle et le numéro de série. Chaque disque a son propre sous-menu : vérification du montage, diagnostic et copie des données de ce disque.
- **Mode : Auto** — affiche le mode d’opération actuel ; un clic bascule entre automatique et manuel.
- **Révoquer toutes les autorisations de l’IA** — annule immédiatement tout ce que vous avez autorisé à l’IA. L’élément affiche le nombre d’autorisations actives ; s’il n’y en a aucune, il est inactif.
- **Ouvrir l’application** — ouvre la fenêtre du programme.
- **Quitter** — ferme complètement le programme ; la surveillance des disques s’arrête.

Les autres éléments ouvrent les sections du programme portant le même nom.

Voici la liste des disques dans **État**:

![Menu de l’icône de la zone de notification](images/fr/tray_status.png)

## Sections du programme

- **Aperçu** — une carte par disque : le verdict en mots simples, la raison et un bouton avec l’action utile. **Détails** ouvre les valeurs SMART, les graphiques et la prévision. On y voit aussi les partitions montées : nom, système de fichiers, espace occupé et libre.
- **Historique des contrôles** — tous les contrôles et actions pour tous les disques, avec des filtres. Le rapport de chaque contrôle peut être ouvert, copié ou enregistré.
- **Diagnostic** — contrôles séparés : autotest, surface, journal d’erreurs, câble et port, détection des fausses clés USB.
- **Maintenance** — libération de l’espace inutilisé du SSD (TRIM), économie d’énergie et bruit, réparation de secteurs, micrologiciel, redémarrage d’un disque bloqué. Le bouton **Effacer le disque…** remplit le disque de zéros avant une vente : les données ne pourront pas être récupérées.
- **Récupération de données** — copie d’un disque défaillant, recherche de fichiers supprimés, récupération de partitions, vérification du système de fichiers.
- **Test de vitesse** — vitesse de lecture et d’écriture comparée à la norme pour ce type de disque. **Graphique de vitesse rapide…** montre en une minute environ la vitesse sur tout le disque et n’écrit rien.
- **Paramètres** — langue, apparence, taille de police, démarrage, fréquence des contrôles, accès de l’IA, composants.

## Contrôle complet

Le bouton **Contrôle complet** de la carte ouvre le contrôle complet. Il avance par étapes : état SMART, journal d’erreurs du disque, journal système, temps de réponse, autotest court et prévision. Les étapes longues se choisissent à part : lecture de toute la surface, autotest long, test de vitesse, contrôle de la clé USB.

- Le contrôle peut être mis en pause, arrêté et repris plus tard, même après un redémarrage du programme.
- Une étape peut être lancée seule avec le bouton **Celle-ci seulement**.
- Pendant le contrôle, l’ordinateur ne se met pas en veille tout seul.
- À la fin, vous voyez le résultat : **Disque en bon état**, **Il y a des remarques**, **Copiez vos données importantes** ou **Vérification inachevée**.
- **Enregistrer le rapport** enregistre le résultat dans un fichier, et l’entrée reste dans **Historique des contrôles**.
- La vitesse, la latence et les IOPS du rapport viennent d’un seul test, dont le nom figure à côté. **SEQ1M** : grands blocs à la suite ; **RND4K** : petits blocs au hasard, ce qui est toujours beaucoup plus lent.

## Quand le programme vous prévient

Une notification arrive dans ces cas :

- **L’état général est devenu jaune ou rouge.** La notification arrive au moment du changement. Tant que la couleur ne change pas, elle n’est pas répétée, même si un autre disque présente une remarque. **Aperçu** montre toujours le tableau complet.
- **Un disque ne répond plus.** Le programme a trouvé des erreurs de liaison dans le journal système ou n’a pas reçu de réponse. L’icône devient noire et la fenêtre du programme s’ouvre.
- **L’usure mécanique augmente vite.** Un disque dur a parqué ses têtes ou s’est arrêté plus de 15 fois en 24 heures. Répétition au plus toutes les 6 heures. Un mode plus doux dans **Économie d’énergie et bruit** aide en général.
- **Une IA demande l’autorisation** de lancer un test ou une réparation (voir la section sur les assistants IA).

Pour ne pas vous déranger, le même avertissement sur un disque arrive au plus une fois toutes les 5 minutes, et un avertissement critique au plus une fois par minute.

**Réglage.** Les avertissements sur l’état des disques s’activent avec **Prévenir si un disque a un problème** dans **Paramètres**. Les notifications d’erreurs du contrôleur et le mode d’envoi sont au même endroit, derrière le bouton **Pour les spécialistes…**.

## Comment les erreurs sont comptées

Le disque tient ses propres compteurs d’erreurs. La plupart s’accumulent pendant toute la vie du disque et ne sont jamais remis à zéro. Les anciennes erreurs ne sont donc pas en soi une raison de s’inquiéter.

**La règle principale : c’est la hausse qui alerte, pas le nombre.** Le programme retient la valeur du compteur d’après le numéro de série du disque. Si elle a augmenté, l’avertissement reste 7 jours après la dernière hausse. Si le compteur ne bouge plus pendant 7 jours (par exemple, vous avez changé le câble), l’avertissement disparaît de lui-même.

- À la première rencontre avec un disque, le nombre actuel sert de point de départ.
- Si le numéro de série est inconnu, la hausse ne peut pas être vérifiée et tout nombre supérieur à zéro est traité comme un problème.
- Les secteurs instables font exception : ce n’est pas un historique mais un problème actuel, ils alertent donc toujours.
- Les dommages du disque lui-même (secteurs remplacés ou irrécupérables, erreurs de support) sont aussi une exception : tant que le programme n'a pas vérifié que le nombre n'augmente pas, l'état est jaune. S'il n'augmente pas, l'état est vert, et à partir de 50 une note signale d'anciens dommages. Les erreurs de support NVMe donnent l'état jaune quel que soit le nombre.

| Valeur | Jaune | Rouge |
|---|---|---|
| Température d’un disque SATA | dès 45 °C | dès 65 °C |
| Température NVMe | dès 70 °C | dès 80 °C |
| Secteurs remplacés, SATA (en hausse) | dès 1 | dès 50 |
| Secteurs instables | — | dès 1 |
| Erreurs de lecture non corrigibles (en hausse) | — | dès 1 |
| Erreurs de transfert dans le disque, End-to-End (en hausse) | — | dès 1 |
| Le disque n’a pas répondu à temps (en hausse) | dès 1 | dès 10 |
| Erreurs de câble, CRC (en hausse) | dès 1 | jamais |
| Usure NVMe | dès 85 % | dès 98 % |
| Usure des autres SSD | dès 80 % | dès 95 % |
| Mémoire de réserve NVMe | près de la limite | à la limite ou en dessous |
| Erreurs d’intégrité NVMe (en hausse) | dès 1 | — |
| Entrée dans le journal d’erreurs du disque | au cours des 24 dernières heures de fonctionnement | — |
| Autotest ou bilan général SMART | — | échec |

Les erreurs de câble ne rendent jamais un disque rouge : le coupable est presque toujours le câble ou le connecteur, pas le disque.

## Comment la prévision est établie

La prévision montre le risque de panne, la durée attendue et le degré de confiance. Elle est calculée par les règles du programme, pas par une IA.

- Chaque problème ajoute des points : une valeur sous la limite du fabricant 20, un compteur critique en hausse 15, un compteur moins important 5. La température, l’usure et les heures de fonctionnement comptent aussi.
- Le total donne le niveau : **Faible** — moins de 15, **Moyen** — dès 15, **Élevé** — dès 40, **Critique** — dès 70.
- La liste **Sensibilité**, derrière le bouton **Pour les spécialistes…**, change la sévérité : en mode élevé les limites baissent de 10 points, en mode faible elles montent de 10.
- C’est une probabilité, pas une garantie. Un disque peut tomber en panne sans prévenir, une sauvegarde est donc toujours nécessaire.

## Que faire si un disque risque de tomber en panne

1. **Copiez vos fichiers importants** sur un autre disque ou dans le cloud. C’est l’essentiel.
2. Si le disque se bloque, claque ou disparaît, ouvrez **Récupération de données** → **Copier le disque entier** : la copie commence par les zones saines.
3. **Ne formatez pas et ne réparez pas le disque** tant que les données ne sont pas copiées : cela accélère la panne.
4. Ne redémarrez pas l’ordinateur sans nécessité : le disque pourrait ne plus repartir.
5. En cas de doute, cliquez sur **Signaler un problème** dans cette section et envoyez le fichier à un spécialiste.

## Différence entre HDD et SSD

- **HDD** — disque dur à plateaux tournants. Plus lent, bruyant, sensible aux chocs, usure mécanique. Moins cher à capacité égale.
- **SSD** — mémoire sans pièces mobiles. Plus rapide, silencieux, insensible aux secousses, mais avec un nombre d’écritures limité.
- **NVMe** — le type de SSD le plus rapide, relié directement à la carte mère.

Le programme choisit les contrôles selon le type : pour un HDD, la surface compte le plus, pour un SSD, la durée de vie restante.

## Pourquoi certaines informations manquent en USB

Beaucoup d’adaptateurs USB **ne transmettent pas** les données d’autodiagnostic du disque, et le programme ne peut pas les obtenir.

- Ce n’est pas une panne : le disque peut être en parfaite santé.
- Dans la liste, un tel disque est en général gris.
- Essayez un autre adaptateur ou port et, pour un contrôle précis, branchez le disque à l’intérieur de l’ordinateur.
- La copie de fichiers et le contrôle de surface fonctionnent en général en USB.

## Clés USB et cartes mémoire

Les clés USB ne communiquent pas leur état de santé. Ce n'est pas une panne.

- À la place d'un verdict, la carte indique **Pas d'autodiagnostic** ; on y voit aussi le nom, l'étiquette, le système de fichiers et l'espace.
- **Détails** ne contient ni température, ni heures de fonctionnement, ni pronostic, ni valeurs SMART : une clé n'en a pas.
- **Contrôle complet** ouvre le contrôle. Le **Contrôle de la clé USB** montre si la capacité réelle correspond à celle annoncée.
- Le système peut signaler que la clé USB manque de place. C'est normal : les fichiers de test sont supprimés après le contrôle.
- Le test de vitesse fonctionne pour les clés USB.
- Dans **Contrôle complet**, le test de vitesse d’une clé USB ou d’une carte ne fait que la lire : rien n’est écrit, et il fonctionne même si la carte n’est pas ouverte dans le gestionnaire de fichiers. La vitesse d’écriture se mesure dans la section **Test de vitesse**.
- Une carte **Aucune donnée** signifie que le disque est branché mais n'a pas pu être lu : le modèle et la taille sont affichés.
- **Effacer le disque…** dans Maintenance remplit une clé USB ou une carte mémoire de zéros. Une carte n'a pas de numéro de série — l'assistant demande à la place de saisir le nom du disque (par ex. sdg) dans la liste à gauche.
- Si vous avez retiré ou changé la carte, rouvrez l'assistant : avant d'écrire, le programme vérifie que le même support est toujours en place et refuse en cas de changement.
- Le bouton **Vérifier le lecteur et la carte** dans « Détails » détermine ce qui ne va pas : le lecteur, le contact ou le support lui-même. La vérification ne fait que lire et demande le mot de passe.
- Réponses de la vérification : « le lecteur ne répond pas » — vérifiez le lecteur, le câble et le port ; « pas de carte ou pas de contact » — insérez la carte à fond ; « ne s'initialise pas » — réinsérez-la ou essayez un autre lecteur ; « non reconnue » — la carte ne donne pas sa capacité ; « support illisible » — ne le formatez pas, récupérez les données ; « zones vérifiées lisibles » — le contrôle rapide est réussi, mais seul « Contrôle complet » examine toute la carte. La progression et le résultat de chaque étape s’affichent dans les détails.
- Si le lecteur lui-même est en cause, la vérification le dit et montre ses réponses. « Répond avec un mauvais numéro » est un défaut du lecteur, pas de la carte : le bouton **Contourner l’erreur du lecteur** permet de lire malgré tout. Le lecteur se déconnecte quelques secondes puis revient ; jusqu’au redémarrage, ses cartes sont en lecture seule. « Se tait pendant la lecture » — changez de port ou de lecteur. « Lu différemment » — copiez avec **Récupérer les fichiers**.
- Le programme reconnaît une carte par la marque de son système de fichiers. Si des erreurs y ont déjà été trouvées, une notification et une ligne sur la carte apparaissent à la connexion ; une nouvelle vérification réussie retire l'avertissement, mais l'enregistrement d'erreur reste dans l'historique. Le formatage change la marque — la carte peut ne pas être reconnue ; une copie clonée par image garde la même marque.
- La carte indique aussi « Cette carte n'a pas encore été vérifiée » pour une carte neuve et avertit « La carte ou le lecteur défaille » en cas d'erreurs de lecture ou de réinitialisations USB fréquentes dans le journal système.
- Dans les **Détails** de la carte, le bloc **Lecteur de carte** indique le modèle du lecteur et ses emplacements : lequel contient une carte et lequel est vide.
- Le bouton **Récupérer les fichiers** sur la carte et dans les **Détails** copie les fichiers d'une carte malade : elle est montée en lecture seule, chaque fichier est lu deux fois et comparé. Si le lecteur se bloque — pause, débranchez-le et rebranchez-le ; la reprise sur une autre carte est refusée. « Endommagé » signifie que le fichier a été lu mais que les lectures ont divergé ; l'illisible ne peut pas être récupéré — une image est créée pour cela.
- Le bouton **Créer une image** enregistre toute la carte mémoire dans un seul fichier sur un autre disque : choisissez le disque dans la liste, rien n’y est effacé. **Fichier image…** permet de choisir un autre dossier. Si la carte est ouverte dans le système, le programme propose de la démonter. Les lecteurs de cartes connectés, même vides, sont listés en bas du résumé.
- Si tout n’a pas été récupéré, cliquez sur **Réessayer en mode doux** dans le rapport. Trois options : petits blocs (le lecteur se bloque), plus de relectures (lectures divergentes) et conserver la partie lisible (fichier illisible). Seuls les fichiers endommagés et non récupérés sont relus.
- Le bouton **Extraire les fichiers d'une image** dans le rapport de sauvetage extrait les fichiers d'une image déjà créée : d'abord par les entrées du système de fichiers — les noms et les dossiers reviennent, une case ajoute aussi les supprimés — et ce que le système de fichiers a oublié est trouvé par PhotoRec par contenu. La méthode « par contenu » ne connaît ni noms ni dossiers : ces fichiers arrivent en f0001.jpg. Tant que les données ne sont pas sauvées, n'utilisez pas la carte et ne la formatez pas — les nouvelles prises écrasent les photos supprimées. « Endommagé » — le fichier n'a pas été lu entièrement ou le décodeur a trouvé une corruption ; ces fichiers ne sont pas supprimés.


## Sauvegardes planifiées

DiskManager **ne fait pas** de sauvegardes planifiées. Des programmes éprouvés existent pour cela :

- **[Déjà Dup](https://wiki.gnome.org/Apps/DejaDup)** — copie automatique et simple de vos fichiers.
- **[Timeshift](https://github.com/teejee2008/timeshift)** — instantanés du système pour revenir en arrière après une mauvaise mise à jour.

La section **Récupération de données** sert à autre chose : elle sauve les données d’un disque déjà défaillant. Vérifiez bien quel disque est choisi comme destination : tout son contenu sera effacé.

## Signaler un problème

1. Cliquez sur **Signaler un problème** dans cette section et choisissez où enregistrer l’archive ZIP.
2. Joignez l’archive à un signalement de problème sur [GitHub](https://github.com/solvikit/diskmanager/issues).
3. Elle ne contient que des informations techniques : état du disque, historique, prévision et données système. **Aucun fichier personnel n’y figure**, et le numéro de série est masqué, mais le modèle du disque est indiqué.

S’il y a plusieurs disques, l’archive concerne le disque sélectionné, ou le premier de la liste si aucun ne l’est.

## Modes simple et expert

- **Simple** — conseillé à tous : textes clairs et actions sûres uniquement.
- **Expert** — détails techniques et opérations dangereuses.

**Pour l’activer :** **Paramètres** → **Pour les spécialistes…** → **Avancé** → **Mode expert** → **Activer**. Il faut saisir la phrase `I KNOW WHAT I AM DOING`. Le même bouton le désactive sans confirmation.

**Ce qui apparaît :** les onglets **Dépendances et base de connaissances** et **Serveur MCP**, la réparation du système de fichiers, la réinitialisation matérielle du disque et les descriptions techniques.

Le sélecteur de mode d’opérations du menu de l’icône fonctionne à part : en mode **Auto**, le programme ne fait qu’observer ; les actions dangereuses ne sont possibles qu’en mode **Manuel**.

## Réglages et composants

- **Langue et taille de police.** La nouvelle langue s’applique après le redémarrage du programme.
- **Fréquence des contrôles.** D’une fois par minute à une fois par heure ; 5 minutes suffisent en général.
- **Alertes par e-mail…** Le programme envoie un e-mail quand un disque commence à tomber en panne. Les e-mails ne partent que lorsqu’il est lancé.
- **Composants.** En bas de la section, vous voyez quels programmes manquent et à quoi ils servent. Installez-les avec le bouton **Installer**.
- Les réglages sont dans `~/.config/diskmanager/config.ini`, l’historique dans `~/.local/share/diskmanager/`.

## Assistants IA : connexion par MCP

Vous pouvez relier le programme à un assistant IA compatible avec le protocole MCP (par exemple Claude, Cursor ou Windsurf). Il pourra lire les données des disques, les expliquer en mots simples et, avec votre autorisation, lancer des contrôles. L’accès est désactivé par défaut.

**Comment le connecter :**

1. Dans le programme, ouvrez **Paramètres** → **Accès de l’IA** et activez **Autoriser les assistants IA à utiliser le programme**.
2. Ajoutez le serveur aux réglages MCP de votre assistant IA :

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

3. Pour Claude Code, une commande suffit : `claude mcp add diskmanager -- /opt/diskmanager/bin/diskmanager-mcp`
4. Redémarrez l’assistant IA et demandez : « Quels disques sont connectés ? »

**Ce que l’IA peut lire :** la liste des disques, les valeurs SMART, la prévision, l’historique des contrôles, le journal d’erreurs du disque et l’évolution de chaque valeur.

**Important pour la confidentialité.** Le programme lui-même n’envoie pas les données des disques sur Internet. Mais l’assistant IA reçoit les modèles, numéros de série et valeurs des disques, et s’il fonctionne dans le cloud, ces données parviennent à son propriétaire. Si cela ne vous convient pas, utilisez une IA locale (section sur Ollama).

## Analyse et prévision avec l’IA

Une fois l’assistant connecté, posez vos questions simplement. Exemples :

- « Vérifie l’état de tous les disques et dis-moi lequel remplacer en premier. »
- « Montre l’évolution des secteurs remplacés sur /dev/sda et explique si la hausse s’accélère. »
- « Compare le dernier contrôle de surface avec le précédent. »
- « Lis le journal d’erreurs : le problème vient-il du disque ou du câble ? »
- « Fais une prévision à six mois d’après l’usure du SSD et la température. »
- « Fais un plan : que contrôler aujourd’hui et dans un mois ? »

**Pour obtenir une réponse utile :**

- Laissez le programme fonctionner au moins quelques jours : les tendances viennent de l’historique accumulé.
- Demandez à l’IA de citer les valeurs et les dates sur lesquelles elle s’appuie, et comparez-les avec le programme.
- La prévision de l’IA est un avis. Elle ne change pas l’évaluation du programme, et la décision de remplacer un disque vous revient.

**Tests et réparations à la demande de l’IA.** Trois options de la rubrique **Accès de l’IA** permettent à l’IA de demander des actions. Toutes sont désactivées par défaut :

- **Tests sans écriture : autotest, contrôle de la surface** — les données ne changent pas.
- **Réparation du système de fichiers et test badblocks** — écrit sur le disque, faites donc une copie avant.
- **Actions dangereuses : réécriture de secteurs et réinitialisation du disque** — une partie des données peut être perdue.

**Comment cela se passe :**

1. L’IA fait sa demande et une fenêtre apparaît : quel disque, ce qu’elle veut faire, pour combien de temps et pourquoi.
2. **Autoriser…** demande le mot de passe, **Modifier l’étendue** permet de retirer le superflu. Fermer la fenêtre revient à refuser.
3. Les actions dangereuses exigent une case à part et une réponse sur l’existence d’une copie des données.
4. À la fin du délai, l’IA ne peut rien commencer de nouveau, mais ce qui est lancé se termine. **Révoquer toutes les autorisations de l’IA** arrête cela aussi.

Sur le disque système, l’IA n’a droit qu’à l’autotest. Formater, effacer et copier des disques ne lui est jamais possible.

## IA locale (Ollama)

Fonction expérimentale : un modèle sur votre ordinateur explique la prévision en mots simples. Les données ne partent pas sur le réseau. **Le risque est toujours évalué par les règles du programme**, le texte de l’IA n’y change rien.

1. Installez Ollama : `curl -fsSL https://ollama.com/install.sh | sh`
2. Téléchargez un modèle, par exemple : `ollama pull qwen2.5:3b`
3. Ouvrez **Paramètres** → **Pour les spécialistes…** et activez **Activer la couche LLM (explications et conseils)**.
4. Cliquez sur **Vérifier la connexion** et choisissez un modèle si vous le souhaitez.

- **Modes :** **Explications seulement** ou **Explications + conseils** (les conseils sont signalés à part).
- **Où le voir :** dans le bloc **Explication de l’IA (expérimental)** de la prévision et dans une ligne du rapport du contrôle complet.
- Le modèle ne reçoit que des faits techniques : type de disque, température, problèmes trouvés. Le numéro de série et les chemins de fichiers ne sont pas transmis.
- Si Ollama est arrêté ou répond trop lentement, le bloc n’est simplement pas affiché.
- Les petits modèles peuvent se tromper et maîtriser moins bien certaines langues.

## Raccourcis clavier

- **F5** — actualiser l’état des disques.
- **F1** — ouvrir l’aide.
- **Ctrl + ,** — ouvrir les réglages.

## Questions fréquentes

**Le programme ne voit pas un disque.** Rebranchez-le. S’il est absent aussi dans les autres programmes, le problème vient du câble, du port ou du disque lui-même.

**Un mot de passe administrateur est demandé.** Certains contrôles exigent des droits système. Si vous annulez, le contrôle ne démarre tout simplement pas.

**Beaucoup d’erreurs, mais le disque est vert.** C’est normal si les erreurs sont anciennes et n’augmentent plus. Voir la section sur les compteurs.

**Comment fermer complètement le programme.** Clic droit sur l’icône de la zone de notification → **Quitter**. Si vous fermez seulement la fenêtre, la surveillance continue.

**Peut-on travailler depuis le terminal ?** Oui, pour lire les données : `/opt/diskmanager/bin/diskmanager-cli status`. Toutes les commandes s’affichent avec `--help`.

## Pour utilisateurs avancés : techniques du niveau de Victoria

- **Contrôle de la surface** — lecture de tout le disque avec une carte des délais. Les zones au-delà de 150 ms se lisent encore, mais difficilement. Les données ne changent pas. Le programme retient les zones lentes et illisibles, et le rapport du contrôle suivant montre celles qui restent, ont disparu ou sont apparues.
- **Rafraîchir les blocs lents** — un bloc lent est lu puis réécrit avec les mêmes données, et le disque décide lui-même de remplacer ou non le secteur. Uniquement pour un HDD sans adaptateur USB. Le programme démonte lui-même les partitions, puis les remonte. Après l’écriture, il relit les blocs et la carte affiche le nouveau temps de réponse. Faites d’abord une copie : une coupure de courant pendant l’écriture détruit le bloc.
- **Test de positionnement** — lectures avec sauts des têtes. De 5 à 15 ms réguliers, c’est normal pour un HDD ; une forte dispersion indique une usure mécanique. Les données ne changent pas.
- **AAM** — un ancien réglage « plus silencieux ou plus rapide ». Les disques d’après 2010 l’ignorent le plus souvent.
- **HPA et DCO** — zone cachée et réglage de capacité d’usine. Consultation seule : les supprimer peut casser les partitions.
- **Mot de passe du disque (ATA Security)** — seul l’état est affiché : un mot de passe oublié bloque le disque pour toujours.

**Ce que le programme ne fait volontairement pas :** il n’accède pas directement aux ports du contrôleur, ne modifie pas les tables de service du micrologiciel et ne désactive pas de têtes. Il faut pour cela du matériel de laboratoire comme PC-3000.
