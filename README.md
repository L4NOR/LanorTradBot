# 🩸 LanorTradBot

Le bot du serveur Discord officiel LanorTrad.

> **Le site décide, Discord notifie.**
> Le bot lit les données du site ([lanortrad.com](https://lanortrad.com))
> et les recopie dans Discord. Rien ne se ressaisit à la main, rien ne peut
> diverger.

Le serveur est **informatif** : il prévient des sorties, met en relation avec
l'équipe, et recrute. La communauté, elle, vit sur le forum du site — c'est
pour ça qu'il n'y a volontairement aucun salon de discussion.

---

## Démarrer

```bash
pip install -r requirements.txt
```

```bash
cp .env.example .env
```

Renseigne `DISCORD_TOKEN` dans `.env`, puis :

```bash
python -m bot.main
```

En production, PM2 lance `run_v2.py`, qui fait la même chose.

Le bot demande sur quel serveur il travaille. Pour éviter la question :

```bash
python -m bot.main --server prod
```

| Mode | Effet |
|---|---|
| `--server prod` \| `--server test` | choisit le serveur sans poser la question |
| `--no-tasks` | en ligne, commandes actives, **aucune boucle automatique** |
| `--safe` | en ligne et **ne fait rien** (3 cogs seulement) |

Équivalents en variables d'environnement : `LANOR_SERVER`, `LANOR_NO_TASKS`,
`LANOR_SAFE_MODE`.

Le bot ne sert **qu'un serveur à la fois** : tout événement venant d'ailleurs
est ignoré, et toute commande lancée depuis un autre serveur est refusée.

---

## Les commandes

### Pour les lecteurs

| Commande | Ce qu'elle fait |
|---|---|
| `/planning` | le rythme de parution, jour par jour |
| `/atelier` | où en est chaque prochain chapitre, avec la jauge en 6 étapes |
| `/sorties` | les derniers chapitres publiés |
| `/catalogue` | toutes les séries |
| `/serie <nom>` | fiche complète : genres, auteur, note, couverture, étape en cours |
| `/alertes` | choisir les séries qui te pinguent |
| `/marque_page <série> [chapitre]` | retenir où tu t'es arrêté (sans chapitre : le dernier sorti) |
| `/mes_lectures` | ce qu'il te reste à lire, série par série, avec le lien du chapitre suivant |
| `/marque_page_retirer <série>` | oublier une série |
| `/mp_sorties oui\|non` | un MP quand un chapitre sort dans une série où tu as un marque-page (sur demande seulement) |
| `/site` | tous les liens utiles |
| `/postuler` | rejoindre la team scantrad |
| `/aide` | la liste des commandes |

Chaque sortie FR propose notre lien, puis celui de la série sur
[BigSolo](https://bigsolo.org). L'identifiant BigSolo de chaque série est la
clé `bigsolo` de `MANGAS` dans `bot/config.py` ; une série qui n'en a pas
n'affiche que notre lien.

Et chaque **dimanche à 18 h**, le bot poste dans #nouveaux-chapitres le récap
des sorties de la semaine, série par série, avec un lien vers chaque chapitre
(sans ping, et rien si la semaine a été vide). Réglages : `RECAP_*` dans
`bot/config.py`.

### Pour l'équipe

`/release` · `/site_sync` · `/recap` · `/annonce` · `/candidatures` · `/clear` ·
`/lent` · `/verrou` · `/deverrou` · `/timeout` · `/kick` · `/ban` · `/warn` ·
`/warns` · `/delwarn` · `/clearwarns`

`/recap` montre l'aperçu du prochain récap (visible de toi seul) ;
`/recap publier:True` le poste tout de suite, à la place de celui de dimanche.

### L'atelier

Un chapitre = **une fiche**. Une étape = **une ligne**, avec **un bouton** en
face. Tout le parcours tient en trois gestes :

1. le bot te prévient dans le fil du chapitre : « à toi » ;
2. tu glisses tes pages dans ce fil, dix par message, le bot les compte ;
3. tu cliques sur **✅ C'est fini**, la personne suivante est prévenue.

```
📥 Pages     ✅ fait
🧽 Clean     ✅ fait
💬 Trad      👤 Sora · 14/20 · dans 2 jours      [✅ C'est fini]
✍️ Edit      attend la trad
🔍 Q-check   attend l'edit

[📂 Les pages]  [⋯ Autre chose]
```

| Commande | Ce qu'elle fait |
|---|---|
| `/a_faire` | ce qui t'attend, tout ce qui est en cours, ce qui est fait d'avance |
| `/chapitre <série> <numéro>` | ouvre un chapitre, ou retrouve sa fiche |
| `/avant_apres <série> <numéro>` | on dépose l'avant, puis l'après : le bot les montre à tous |
| `/atelier_site` | (staff) régénère `atelier.js` et l'envoie dans le dépôt du site |

Ce qui sert rarement est dans le menu **⋯ Autre chose** : dire où on en est,
plus de temps, rendre l'étape, fixer la sortie visée, et pour le staff
corriger ou supprimer la fiche. Chacun n'y voit que ce qu'il peut faire.

**L'avant/après du Q-check.** `/avant_apres`, dans le fil ou le salon qu'on
veut, qu'il y ait une fiche ou non :

1. le bot demande l'*avant* : on glisse les pages dans la conversation, dix par
   message, puis **✅ L'avant est complet** ;
2. il demande l'*après* : pareil, avec les mêmes noms de fichier (à défaut, le
   même numéro de page). Les pages corrigées suffisent ;
3. **👁️ Montrer à tous** poste l'avant/après au même endroit. Tous ceux qui voient
   le message peuvent tourner les pages, zoomer, et afficher ou non les carrés
   rouges et verts autour des corrections.

Toutes les pages envoyées sont montrées, dans l'ordre. Le menu marque celles qui
ont été corrigées ; une page simplement réexportée est dite identique. Un même
fil peut servir à plusieurs chapitres.

Dans le fil d'une fiche, rien à demander : ce que dépose l'edit est l'*avant*, ce
qui arrive une fois le Q-check commencé est l'*après*, et le bouton **🔍 Avant /
après** les montre dans le fil.

Le bot n'enregistre aucune page : il relit celles du fil quand on demande la
comparaison. Un fil supprimé emporte donc ses pages. Un dépôt rangé sous la mauvaise étape se corrige au bouton, sous
l'accusé de réception. Une archive (`.zip`, `.pdf`) n'est pas ouverte.

**Ajouter des chapitres.** Le bouton **➕ Ajouter** est sur tous les onglets de
`/a_faire`. On donne la série, les chapitres (`260`, `260-262`, `260, 261`), ce
qui est déjà fait, et où les mettre : *En cours* (une fiche et un fil par
chapitre, dix à la fois) ou *D'avance*. Un chapitre qui a déjà sa fiche avance
sur sa fiche.

**Le site fait foi.** Un chapitre en ligne sur le site est sorti : à la synchro
suivante, sa fiche se ferme et il quitte la réserve, même sans `/release`.

**D'avance.** « Clean fait du 248 au 293 », c'est une ligne dans l'onglet
*D'avance* de `/a_faire`, pas quarante-six fiches. Quand un de ces chapitres
s'ouvre avec `/chapitre`, sa fiche démarre à la bonne étape et il quitte la
réserve. Les plages d'une série ne se chevauchent jamais : la plus avancée
garde le terrain (`bot/stock.py`, `python -m bot.stock` pour la vérifier).

Prendre une étape, c'est prendre une **échéance** : 5 jours pour un clean,
4 pour une traduction, 5 pour une édition, 2 pour un Q-check, ajustés au
nombre de pages. Le bot écrit en privé la veille, puis deux jours après la
date, avec les boutons pour répondre dans le message. Passé six jours
de retard, l'étape se libère toute seule. Une étape que personne ne prend
repingue son métier tous les trois jours, puis passe la main au staff. Tous
les délais se règlent dans `bot/config.py` (bloc `ATELIER_`), comme les
titulaires : qui fait quoi, série par série.

**Le suivi public a son salon à lui** — `🛠️・suivi-fabrication`, créé par
`/suivi_setup` avec le rôle `🔔 Suivi de fabrication`. Les alertes de
sorties servent à autre chose : on y prend ses rôles de série et on y
attend un « c'est en ligne ». Cinq messages d'avancement par chapitre au
milieu de ça, et le salon devient illisible pour qui ne voulait que les
sorties. Tant que le salon dédié n'existe pas, le suivi retombe sur les
alertes plutôt que de se taire.

Dans ce salon, le message de l'étape en cours **se réécrit** au lieu de
s'empiler : la jauge monte sous les yeux de qui regarde, et le ping ne
part qu'au changement d'étape. Aucun nom d'équipier, aucune note interne,
aucune échéance — le public suit un chapitre, pas les gens qui le
fabriquent.

### Gestion des rôles

| Commande | Ce qu'elle fait |
|---|---|
| `/roles_ajouter` | un ou plusieurs rôles à des membres précis, aux porteurs d'un rôle, ou à tout le monde |
| `/roles_base` | le rôle de base à tous les membres, avec progression |
| `/roles_retirer` | retire un rôle à tous ceux qui l'ont |
| `/roles_ranger` | remet la hiérarchie dans l'ordre prévu |

Toutes tournent en **simulation par défaut** : `simulation:False` pour appliquer.

### Configuration du serveur

| Commande | Ce qu'elle fait |
|---|---|
| `/perms_roles` | permissions serveur de chaque rôle, et @everyone en lecture seule |
| `/perms_salons` | droits des 22 salons (lecture · panneau · ouvert · équipe · staff) |
| `/onboarding_etat` | ce qui bloque le processus d'accueil Discord |
| `/onboarding_preparer` | ouvre un salon à l'écriture, prérequis de Discord |
| `/onboarding_setup` | écrit les questions d'accueil et l'écran de bienvenue |
| `/publier <page>` | (re)poste les pages de référence |

### Administration

`/panneau_alertes` · `/ticket_setup` · `/recrutement_panel` · `/raid` ·
`/lockdown` · `/backup` · `/logs` · `/dis` · `/ping` · `/serveur` · `/membre`

---

## Ce qui tourne tout seul

| Automatisme | Déclencheur |
|---|---|
| 📅 Calendrier hebdo + atelier, épinglés et mis à jour | toutes les 15 min |
| 🆕 Publication d'un nouveau chapitre, avec couverture et ping | un chapitre de plus dans `chapters.js` |
| 🔍 Annonce d'un avancement d'étape (salon équipe) | changement dans `atelier.js` |
| 🩹 Alerte panne du site dans `#incidents`, puis retour à la normale | 3 échecs de lecture d'affilée |
| 🕒 Relance sur les chapitres qui dorment depuis 21 jours | une fois par semaine |
| 👋 Accueil en MP des nouveaux + rôle lecteur | à l'arrivée |
| 🛡️ Anti-raid, anti-flood, automod | en continu |
| 💾 Sauvegarde de la structure du serveur | chaque semaine |

---

## Architecture

```
bot/
├── main.py        point d'entrée · cloison entre serveurs · modes de lancement
├── config.py      tous les réglages
├── servers.py     registre prod / test + la question au lancement
├── site.py        client du site — la source de vérité
├── siteexport.py  fiches + stock → js/data/atelier.js
├── stock.py       les plages de chapitres faits d'avance (pur, testable seul)
├── resolver.py    retrouve salons et rôles par leur NOM (aucun ID à coller)
├── storage.py     persistance JSON atomique
├── msgcache.py    cache SQLite des messages (logs qui survivent au redémarrage)
├── embeds.py      fabrique d'embeds : une seule identité visuelle
├── atelier/       la fabrication des chapitres
│   ├── chaine.py       les étapes, qui attend quoi (pur, testable seul)
│   ├── pages.py        quelle page appartient à quelle étape (pur)
│   ├── image.py        trouver et montrer ce qui a changé sur une page
│   ├── droits.py       qui peut faire quoi
│   ├── vues.py         la fiche, /a_faire, l'avant/après à l'écran
│   ├── formulaires.py  les formulaires
│   ├── avant_apres.py  /avant_apres : déposer, puis montrer à tous
│   ├── comparaison.py  relire et comparer les pages
│   ├── relances.py     échéances et rappels
│   ├── suivi.py        le suivi public
│   └── pont.py         l'envoi vers le site
└── cogs/
    ├── sitesync.py    planning · atelier · catalogue · publication auto
    ├── releases.py    /release manuel + historique
    ├── atelier.py     les commandes et les boutons de l'atelier
    ├── lectures.py    marque-pages des lecteurs
    ├── recap.py       récap des sorties, le dimanche
    ├── mp_sorties.py  MP de sortie, pour ceux qui le demandent
    ├── alerts.py      panneau des rôles de séries
    ├── content.py     pages de référence (bienvenue, règles, FAQ, lexique…)
    ├── welcome.py     accueil des nouveaux
    ├── tickets.py     support privé par threads
    ├── recruit.py     candidature → test → attribution du rôle
    ├── moderation.py  sanctions
    ├── warns.py       avertissements persistants
    ├── guard.py       automod + anti-raid + anti-flood
    ├── logs.py        journalisation
    ├── backup.py      sauvegardes de la structure
    ├── bulkroles.py   attribution de rôles en masse
    ├── rolesorder.py  rangement de la hiérarchie
    ├── permissions.py droits des rôles et des salons
    ├── onboarding.py  processus d'accueil natif Discord
    ├── info.py        /ping /membre /serveur /site /dis /annonce
    ├── help.py        /aide
    └── errors.py      gestion d'erreurs globale
run_v2.py   point d'entrée PM2
data/       runtime, ignoré par git
tests/      tests hors-ligne du parseur du site
```

### Aucun ID à coller

`resolver.py` retrouve chaque salon par le fragment de son nom et chaque rôle
par son nom exact, puis met le résultat en cache dans `data/resolved_ids.json`.
Au démarrage, les logs disent ce qui a été trouvé :

```
🔎 [info] IDs résolus : 21 salons · 18 rôles (manquants : 0 salons, 2 rôles)
🎭 rôles séries rattachés : ping_tougen → « 🗡️ ⋆ Tougen Anki », …
```

Les **5 rôles de séries existants** sont rattachés par leur nom et ne sont
jamais recréés : les membres restent abonnés quoi qu'il arrive.

### Les pages de référence

`/publier <page>` (re)poste les textes explicatifs du serveur : bienvenue,
règles, FAQ, le site, le forum, le lexique scantrad, le recrutement. Republier
**édite** les messages existants au lieu d'en empiler de nouveaux, et les
mentions de salons se recalculent toutes seules.

---

## Tests

```bash
python -m tests.test_chargement   # chaque cog se charge, sans connexion
python -m tests.test_site         # le parseur des fichiers JS du site
python -m tests.test_aide         # /aide liste toutes les commandes
python -m tests.test_incidents    # erreurs signalées, données sauvegardées
python -m tests.test_atelier      # un chapitre de l'ouverture à la sortie, avant/après
```

Tout tourne hors-ligne. Le parseur du site doit avaler les clés sans
guillemets, les virgules traînantes, les commentaires et le format compact
des chapitres. `/aide` doit lister chaque commande déclarée dans `bot/cogs/`.

Ces tests tournent aussi sur GitHub, à chaque pull request vers `main` et
avant chaque déploiement : si l'un d'eux échoue, rien n'est déployé.

## Quand quelque chose plante

Une erreur imprévue (commande, bouton, formulaire, boucle automatique) est
posée dans `#bot-logs`, une fois par heure au plus pour la même erreur, avec
la fin de la trace. La trace complète reste dans `pm2 logs LanorTradBot`.
Une boucle qui plante repart toute seule au tour suivant.

La sauvegarde hebdomadaire joint les données du bot (`data/*.json` : fiches
de l'atelier, stock, avertissements, tickets, candidatures, historique des
sorties). Pour les restaurer : arrêter le bot, dézipper l'archive dans
`data/`, relancer.

---

## L'ancien bot

La v1 (25 000 lignes, 152 commandes : mini-jeux, boutique, économie, XP,
tournois) a été retirée : ces fonctionnalités servaient un serveur
communautaire, remplacé par le forum du site.

Rien n'est perdu — elle reste accessible en une commande :

```bash
git checkout v1-avant-v2 -- .
```

---

🩸 *LanorTrad — là où les chapitres prennent vie.*
