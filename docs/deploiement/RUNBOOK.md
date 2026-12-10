# RUNBOOK — exploitation de France Transparence

Public : l'exploitant (ou un repreneur) qui doit tout faire depuis zéro, sans autre contexte.
Décision d'hébergement et alternatives : [DECISION.md](DECISION.md). Ce qui exige un humain : [../ACTIONS-HUMAINES.md](../ACTIONS-HUMAINES.md).

**Deux chaînes cohabitent, et il faut savoir laquelle fait quoi** — c'est le point que ce document doit rendre évident :

| | Ce qui publie le site | Ce qui valide le code |
|---|---|---|
| Où | Le **serveur dédié** (scripts `ft-*`, minuteries systemd) | **GitHub Actions** (`.github/workflows/publication.yml`) |
| Quand | Tous les jours ~**05:17 Paris** | Cron **04:45 UTC**, plus chaque push et chaque proposition de fusion sur `main` |
| Effet d'un échec | L'ancienne version reste servie, une alerte part | Une issue `publication-echec` s'ouvre (ou est commentée), assignée au propriétaire du dépôt, avec l'étape et la cible tombées ; **le site n'est pas concerné** |
| Effet d'un succès | Le site public change | Rien n'est mis en ligne ; un cycle **planifié** vert ferme l'issue `publication-echec` ouverte. La page de redirection de l'ancienne adresse part par `pages-redirection.yml`, seulement quand elle change |

Un run CI rouge n'est **jamais** une panne du site, et la validation ne voit **jamais** un site figé. Ne cherchez pas la cause de l'un dans les journaux de l'autre. Le site figé a sa propre sentinelle, extérieure au serveur : le workflow `vigie.yml` et son issue `site-fige` (§ 7).

## 1. Architecture d'exploitation

```
44 sources : publications officielles (data.gouv.fr, DILA, AN, Sénat, HATVP, DGFiP, OFGL, CNCCFP, Eurostat, DREES, INSEE, Direction du Budget, etc.), plus S1, S7-DATAN et S31, étiquetées sur `/donnees`, qui est le catalogue vivant
        │  re-téléchargées à chaque cycle. Quatre dumps que l'amont peut retirer
        │  (scrutins AN, Dosleg, CADA, Datan) et les livraisons nocturnes du JO
        │  (que la DILA retire de son dépôt) ont en plus une copie datée hors
        │  du cache, sur la machine, non servie — pas Sirene, pas de page /archives.
        ▼
SERVEUR DÉDIÉ (Scaleway Dedibox, Ubuntu 22.04), ft-deploy.timer, tous les jours 05:17 Paris (+ 10 min aléatoires au plus)
        git pull → ft-localiser (contrôles d'identité de déploiement, ne modifie rien)
        → make ingest (dans data/france.db, qui persiste d'un cycle à l'autre) → make test (pytest)
        → npm ci → npm test (bloquant) → build export (FT_EXPORT=1) → budget de poids (avertit)
        → contrôles de santé → pré-compression zopfli → BASCULE ATOMIQUE du lien « current »
        ▼
nginx sert /srv/france-transparence/current/ — https://francetransparence.fr
        aucun process Node en production : que des fichiers déjà écrits, déjà compressés
```

Propriétés à connaître :

- **Tout ou rien.** Le lien `current` ne bascule qu'après les contrôles de santé et la pré-compression. Une étape en échec = **rien n'est publié**, la version de la veille continue d'être servie sans interruption, et `ft-alerte` notifie. La bascule est un `ln -sfnT` puis un `mv -Tf` — un `rename(2)` : aucun visiteur ne voit d'état intermédiaire.
- **Contrôles de santé du site généré** : `index.html` présent et titré, `404.html` présent, `api/meta.json` parsable et porteur de `meta.genere_le`, **≥ 900 fiches d'élus**, export **< 950 Mo**, et **aucune URL `koutakou.github.io` résiduelle**.
- **La base persiste d'un cycle à l'autre** (relevé du 21/11/2026) : `ft-deploy` ingère dans `data/france.db` de l'arbre `/srv/france-transparence/app`, et sa mise à jour du dépôt (`git clean -fd`, sans `-x`) garde les fichiers ignorés. Les secours « publication précédente » (`jorf`, `dole`, ODSEN) et les contrôles inter-cycles de P15 jouent donc sur le serveur, jamais en CI, qui part toujours d'une base neuve. Détail et conséquences : [../ACTIONS-HUMAINES.md](../ACTIONS-HUMAINES.md), section « `ft-deploy` ingère-t-il dans une base neuve ou dans la base du dernier cycle ? ».
- **Retour arrière sans rebuild** : les **5** dernières releases sont conservées sous `/srv/france-transparence/releases/`, `ft-rollback` rebascule le lien en quelques secondes.
- **La fraîcheur affichée reste vraie par construction** : elle est calculée depuis `meta_sources` de la base réellement déployée. Un cycle raté ne dégrade pas l'honnêteté du site, il la laisse constater un jour de retard.
- **Coût** : abonnement au serveur dédié + nom de domaine. Ce n'est plus gratuit ; c'est le prix des en-têtes HTTP maîtrisés et du domaine propre (voir DECISION.md).

## 2. URLs et accès

| Quoi | URL |
|---|---|
| Site public | https://francetransparence.fr |
| Ancienne adresse (page de redirection seule) | https://koutakou.github.io/france-transparence/ |
| Dépôt (public) | https://github.com/koutakou/france-transparence |
| Runs de validation CI | https://github.com/koutakou/france-transparence/actions/workflows/publication.yml |
| Issues d'échec CI | https://github.com/koutakou/france-transparence/issues?q=label%3Apublication-echec |
| Issues des 301 d'élus et de l'échéance du cron | https://github.com/koutakou/france-transparence/issues?q=label%3Aredirections-301%2Clabel%3Acron-echeance |
| Runs de la vigie du site | https://github.com/koutakou/france-transparence/actions/workflows/vigie.yml |
| Issues de la vigie (site figé, échéances) | https://github.com/koutakou/france-transparence/issues?q=label%3Asite-fige%2Clabel%3Asite-echeances |

Deux accès distincts, à ne pas confondre :

- **Le serveur**, en SSH, avec les droits root pour les scripts `ft-*` (l'arbre de build appartient à l'utilisateur `ftweb`). C'est le seul accès qui permet de changer ce qui est en ligne.
- **Le compte GitHub `koutakou`**, seul admin du dépôt. Le token OAuth de `gh` n'a pas le scope `workflow` (il ne peut pas pousser de modification sous `.github/workflows/`) ; le push passe donc par une clé SSH dédiée sans passphrase, le remote étant en SSH :

```bash
GIT_SSH_COMMAND="ssh -i ~/.ssh/id_ed25519_ft_deploy -o IdentitiesOnly=yes" git push
```

Clé absente (machine neuve) : rejouer `deploy/creer-repo-github.sh` (§ 6), qui la régénère et l'enregistre.

**La documentation d'exploitation détaillée vit sur le serveur**, dans `/srv/france-transparence/doc/` : `EXPLOITATION.md` en est la porte d'entrée (ce qui tourne, publication, diagnostic, TLS, sécurité, sauvegardes, audience), complétée par des documents spécialisés (performance, fraîcheur, sauvegardes, incidents). Ce RUNBOOK-ci en est le résumé public : en cas de divergence, la doc du serveur fait foi, parce qu'elle est révisée en même temps que les scripts.

## 3. Opérations courantes (sur le serveur)

### Publier maintenant

```bash
ft-deploy                  # cycle complet : git pull → contrôles → ingestion → tests → build → bascule
ft-deploy --sans-ingest    # rebuild sans ré-ingérer (réutilise la base existante) — livrer un correctif d'app
ft-deploy --sans-pull      # rejoue un build sans toucher au dépôt
```

Un `git push` sur `main` ne met **plus rien** en ligne par lui-même : la production se met à jour au cycle suivant, ou immédiatement par un `ft-deploy` lancé à la main. C'est le changement d'habitude le plus important par rapport à l'ancienne chaîne GitHub Pages.

Journal : `/var/log/france-transparence/deploiement.log` (le script y écrit lui-même — un cycle lancé à la main y laisse aussi sa trace), et `journalctl -u ft-deploy`.

### Revenir à une version précédente

```bash
ft-rollback                     # liste les releases disponibles, ne change rien
ft-rollback 20260820-150748     # bascule current vers cette release
ft-rollback --precedente        # bascule vers la release juste avant l'actuelle
```

Instantané, sans rebuild : c'est une bascule de lien symbolique, atomique comme celle de `ft-deploy`.

### Diagnostiquer

```bash
ft-etat              # tableau de bord : révision servie, fraîcheur, dernière sonde, TLS, services, disque
ft-sonde --verbeux   # rejoue les 10 contrôles de disponibilité et les détaille
ft-fraicheur         # fraîcheur RÉELLE des 44 sources amont (--json, --silencieux)
ft-alerte --test     # vérifie que le canal de notification fonctionne vraiment
```

**Ne rechargez jamais nginx par `systemctl reload nginx` seul** : nginx peut refuser une configuration à chaud, journaliser un `[emerg]` et **conserver silencieusement l'ancienne** — pendant que `nginx -t` réussit et que systemd affiche « Reloaded ». Utilisez `ft-nginx-reload`, qui relit `error.log` après le rechargement et vous dit si un `restart` est nécessaire.

### Minuteries en place

Relevé le 21/11/2026 (`systemctl list-timers 'ft-*'`). Heures de Paris, chacune suivie de son décalage aléatoire maximal (`RandomizedDelaySec`).

| Heure | Unité | Rôle |
|---|---|---|
| toutes les 5 min (30 s) | `ft-sonde.timer` | disponibilité (10 contrôles) |
| toutes les 5 min, à la 40e seconde | `ft-audience-continu.timer` | rafraîchit la série d'audience du jour et la page `/_audience/` |
| 03:30 (15 min) | `ft-sauvegarde.timer` | sauvegarde locale |
| 04:12 (10 min) | `ft-audience.timer` | rapport d'audience quotidien |
| 04:15 (15 min) | `ft-sauvegarde-distante.timer` | copie hors-site chiffrée |
| 04:27 (5 min) | `ft-audience-serie.timer` | ingère la journée d'hier dans la série d'audience (`ft-audience-serie --hier`) |
| **05:17 (10 min)** | **`ft-deploy.timer`** | **reconstruction et publication** |
| 06:30 (10 min) | `ft-fraicheur.timer` | fraîcheur des sources amont |

Toutes en `Persistent=true`, sauf `ft-audience-continu` : un déclenchement manqué (serveur éteint) est rattrapé au démarrage. `ft-audience-continu` ne rattrape rien, voulu, car sa page est une vue de l'instant. `ft-audience-serie` et `ft-audience-continu` déclenchent une alerte en cas d'échec (`OnFailure=` vers l'unité `ft-alerte-echec`). Une journée ingérée à la main en cours de journée reste partielle (`complet=0`) : la rejouer le lendemain par `ft-audience-serie --jour AAAA-MM-JJ`, sous le verrou `/run/ft-audience-serie.lock`.

## 4. Diagnostic d'un échec de publication

Où regarder, dans l'ordre : `ft-etat` → `tail -n 40 /var/log/france-transparence/deploiement.log` → `journalctl -u ft-deploy -n 50`. L'étape en échec est nommée dans le journal.

Quatre familles de panne :

1. **Contrôle d'identité de déploiement** (`ft-localiser`, sortie 4) — l'arbre qui allait être construit n'annonce pas la bonne adresse, le bon hébergeur ou le bon responsable de traitement.
   Conséquence : aucune. Le build n'a pas eu lieu, le site de la veille est servi.
   Conduite : lire les contrôles KO — chacun dit quoi faire. **La correction se fait en amont** (dépôt), ou par variables d'environnement de build (`NEXT_PUBLIC_SITE_URL`, `NEXT_PUBLIC_HEBERGEUR_*`). Le script ne corrige rien, et c'est voulu : ce qui est publié doit être ce qui est versionné.
   **Contrôle 8, seuils de fraîcheur.** Il compare `/etc/france-transparence/fraicheur.conf` (référentiel de `ft-fraicheur`) au tableau `SEUILS_SOURCES` de `app/src/lib/fraicheur.ts`, lu par son chemin. Deux causes possibles d'échec :
   - **le fichier a été déplacé ou renommé dans le dépôt** : mettre à jour la variable `FICHIER_SEUILS_APP` de `/usr/local/bin/ft-localiser`. C'est ce qui a figé le site du 12 au 20/11/2026 (JOURNAL.md, décision 55). La règle vaut pour tout fichier lu par un script `ft-*` (en tête de [../ACTIONS-HUMAINES.md](../ACTIONS-HUMAINES.md)).
   - **un seuil a changé d'un seul côté** : reporter la valeur dans les deux fichiers, le motif de chaque seuil étant écrit sur sa ligne dans `fraicheur.ts`.
   Depuis le 21/11/2026, le contrôle lit aussi les lignes qui portent des champs en plus (`editionFigee: true`) : 44 seuils comparés sur 44.
2. **Source amont cassée** (ingestion ou tests) — un producteur de données a changé une URL, un format, ou est indisponible.
   Conséquence : **aucune** — le site reste sur la veille, et la page [/donnees](https://francetransparence.fr/donnees/) continue d'afficher la vraie fraîcheur de chaque source.
   Conduite : identifier le pipeline fautif ; reproduire avec `make ingest-<source>` ; si l'amont est juste indisponible, ne rien faire (le cycle réessaie demain) ; si le format a changé, corriger `pipelines/ingest_<source>.py` et ses tests, ouvrir une proposition de fusion (la CI la vérifiera), fusionner. La CI quotidienne voit ces pannes **le jour même, après** le serveur (cron de 04:45 UTC, départs réels en fin de matinée) : son intérêt est de les signaler par une issue avant le cycle du lendemain, pas de les devancer.
   Cas déjà absorbé par le code : le zip des vues séparées du lobbying HATVP (S4) publié sans ses vues, avec une vue vide, illisible ou injoignable (vu le 23/10 et du 09 au 10/12/2026). `ingest_lobbying` se replie alors seul sur le JSON intégral de la HATVP (`pipelines/lobbying_json.py`), avec un `WARNING … REPLI sur le JSON intégral` dans le journal et l'origine écrite dans les notes de S4 sur `/donnees`. Rien à faire ; le cycle ne s'arrête que si le JSON fait défaut lui aussi.
2 bis. **Perte de rattachement HATVP** (`pipelines/ingest_hatvp_declarations.py`) — l'ingestion s'arrête sur `perte de rattachement : N déclaration(s) toujours publiées par la HATVP ne sont plus rattachées`.
   Conséquence : **aucune** — rien n'a été écrit, le site reste sur la veille. Mais l'ingestion étant tout-ou-rien, **les pipelines en aval n'ont pas tourné** : le cycle entier est à relancer — en DEUX temps : d'abord P15 seul avec l'acquittement (ci-dessous), puis `ft-deploy` complet, qui rejoue les 31 pipelines.
   Ce que ça veut dire : une déclaration d'intérêts que la HATVP publie **toujours** a cessé d'être rattachée à un élu qui porte **encore** une fiche. Ce n'est ni un retrait amont ni une fin de mandat — ces deux cas-là passent sans bruit. C'est presque toujours l'état civil d'un élu qui a changé dans `elus` (P7/P9 réécrivent nom, prénom et date de naissance à chaque cycle), ou un homonyme de la même année qui vient d'y entrer et fait renoncer le repli d'orthographe.
   Conduite : le message nomme **au plus huit** élus et huit uuid, et le dit par un « … ». La liste complète part sur la **sortie d'erreur du cycle** — ligne `perte de rattachement, liste complète (N) : …` : à l'écran si vous avez lancé `ft-deploy` à la main, dans `deploiement.log` si c'est la minuterie qui l'a lancé. ⚠️ **Un `ft-deploy` lancé à la main n'écrit PAS la sortie des pipelines dans le journal** — seule l'unité systemd redirige `StandardError` vers le fichier, et 40 des 44 cycles enregistrés n'y portent aucune ligne de pipeline. Ne fermez pas le terminal avant d'avoir relevé la liste. Ouvrir ensuite une ou deux fiches concernées sur `/elus/<id>` et comparer à `https://www.hatvp.fr` : si l'appariement doit être réparé, c'est un correctif de pipeline (proposition de fusion, la CI vérifiera). 🛑 **L'acquittement n'est PAS une réparation : c'est un interrupteur de perte de données, et il est irréversible.** Un uuid acquitté n'est pas écrit en base ; au cycle suivant il ne figure plus dans l'état précédent, et le contrôle se taira sur lui **pour toujours**. Ne l'employer que si la perte est réelle et assumée — l'élu a bien changé d'identité et la déclaration ne lui revient plus :
   ```
   sudo -u ftweb env FT_P15_PERTES_ACQUITTEES='<uuid>,<uuid>' \
     bash -c 'cd /srv/france-transparence/app && make ingest-hatvp_declarations'
   ```
   puis **`ft-deploy` tout court**, et surtout PAS `--sans-ingest`. Le raisonnement, qui a été faux ici jusqu'au 26/08/2026 : il est exact que l'acquittement **ne traverse pas** `ft-deploy` (`/etc/sudoers` porte `env_reset`, `ft-deploy` appelle les pipelines par `sudo -u ftweb --set-home bash -c` ; mesuré : la variable arrive vide) — mais **il n'a plus à le traverser**. La commande ci-dessus a déjà réécrit `hatvp_decl_interets` sans les uuid acquittés : ils ont quitté l'état précédent, le contrôle n'a plus rien à leur reprocher, et le cycle complet passe (mesuré par `test_gardefou_perte_acquittee_une_par_une_laisse_passer`, qui rejoue un second cycle **sans** la variable). ⚠️ `--sans-ingest` ne relancerait **aucun** pipeline (il pose `INGESTION=0` et saute `make ingest`) : le site serait rebâti sur les tables en aval laissées à l'état d'avant l'échec — exactement ce que la ligne « le cycle entier est à relancer » ci-dessus interdit. Deux messages voisins relèvent de la même famille : `rubrique effondrée : <rubrique> passe de N lignes à 0` (une balise amont a été renommée hors de la liste blanche `RUBRIQUES` — correctif de pipeline, **jamais** d'acquittement ; ce contrôle-là est délibérément posé AVANT la perte de rattachement, pour qu'un message acquittable ne masque jamais une rupture de lecture qui ne l'est pas), et les avertissements `hatvp_decl_interets existe mais est VIDE` / `hatvp_decl_lignes existe mais est VIDE` : les deux contrôles inter-cycles sont sans mémoire ce cycle-ci et redeviennent opérants au suivant. ⚠️ **La lecture de ces deux avertissements a changé le 26/08/2026** : ils signalaient jusque-là un cycle mort en cours d'écriture, cause qui n'existe plus — `ecrire()` ouvre une transaction explicite, un cycle qui échoue laisse la base du cycle précédent intacte. Les voir aujourd'hui, c'est que la table a été vidée **hors du pipeline** : restauration partielle, écriture manuelle, migration. Ne pas relancer le cycle en croyant réparer : chercher d'abord ce qui a touché la base. Corollaire à connaître : **ces deux contrôles ne sont jamais exercés par l'intégration continue**, qui part toujours d'une base neuve — ils ne vivent que sur le serveur. 🛑 **Un message que vous ne verrez PAS, et qui coûte plus cher que celui-ci : `… se détachent de N élu(s) qui ne figurent plus parmi les fiches publiées (fin de mandat attendue) — SANS RETOUR`.** C'est un AVERTISSEMENT, pas un échec : le cycle réussit, le site se publie, personne n'est réveillé. Le prix est que ces uuid quittent la mémoire du garde-fou **définitivement**, comme s'ils avaient été acquittés — sauf que personne ne l'a décidé. Si l'élu retrouve sa fiche ensuite (P7/P9 réparé, **renouvellement du Sénat du 27/09/2026**, fusion des doublons `rne-*`) pendant que sa déclaration reste détachée, **plus rien ne le dira jamais**. Des trois voies qui font oublier un uuid, c'est la seule automatique : si vous voyez « SANS RETOUR » dans `deploiement.log`, relevez les uuid le jour même — au cycle suivant ils auront disparu de la base comme du contrôle.
2 ter. **Intégrité des élus en échec** (`pipelines/ingest_integrite.py`, P7) — l'ingestion s'arrête sur n'importe quelle levée de ce pipeline : volumétrie RNE invraisemblable, `liste.csv` sous le seuil de 10 000 lignes, colonnes du CSV des conseillers municipaux qui ont dérivé.
   Conséquence : **aucune sur les données, depuis le 26/08/2026** — l'écriture de P7 est atomique (`appliquer_schema()` ouvre un `BEGIN IMMEDIATE`, le schéma n'est plus appliqué par `executescript`, qui validait implicitement). `hatvp_declarations`, `hatvp_agregats`, `rne_cm_agregats` et les alertes A1 gardent intégralement leur contenu du cycle précédent, et le site reste sur la veille. `elus` n'est de toute façon jamais écrasée, seulement complétée.
   🛑 **Ce que ça valait AVANT le 26/08/2026, et pourquoi la conduite a changé** : les trois `DROP TABLE` du schéma partaient sur disque avant le premier `INSERT`, et le `rollback()` n'annulait que les insertions. Une panne laissait les trois tables **existantes et vides** — mesuré sur une copie de la base servie : **13 277 / 37 / 104 lignes devenaient 0 / 0 / 0**. Le piège n'était pas dans le cycle qui échoue (il ne publie rien) mais dans le geste d'après : **`ft-deploy --sans-ingest` aurait rebâti et PUBLIÉ le site sur ces tables vides**, sans qu'aucun contrôle de santé ne s'y oppose — celui qui compte les fiches (`NB_ELUS ≥ 900`) lit `elus`, que P7 n'efface jamais. Un site à zéro déclaration HATVP passait tous les contrôles.
   Conduite : identifier la levée dans `deploiement.log` ; reproduire avec `make ingest-integrite` ; corriger le pipeline et ses tests, ouvrir une proposition de fusion. **Ne rien restaurer** : la base est saine. `--sans-ingest` est de nouveau sans danger ici, mais reste inutile — il ne relancerait aucun pipeline.
3. **Échec build ou contrôles de santé** — régression de code, ou site généré invalide (< 900 fiches, ≥ 950 Mo, `koutakou.github.io` résiduel…).
   Conduite : reproduire en local (`make build-static`), corriger, fusionner ; si le coupable est un commit récent, `ft-rollback` remet immédiatement le site d'avant pendant que la correction se prépare.
4. **Problème machine ou réseau** (disque plein, inodes, nginx tombé, certificat) — `ft-sonde` le voit dans les 5 minutes et alerte ; `ft-etat` le résume.

**Un échec de la CI GitHub Actions ne relève d'aucune de ces familles** : il ouvre ou commente une issue `publication-echec` — dont le titre et le commentaire du jour nomment l'étape, la cible `make` et les lignes d'erreur — et signale un problème de code ou de source amont — que le serveur a pu rencontrer le matin même (le vérifier avec `ft-etat`) et qu'il rencontrera au cycle suivant s'il n'est pas corrigé. Le site en ligne, lui, n'en dépend pas. L'issue se ferme d'elle-même au premier cycle planifié vert.

## 5. Rollback

Deux rollbacks distincts, pour deux problèmes distincts :

- **Le site est mauvais maintenant** (données amont aberrantes, régression visuelle passée entre les mailles) → `ft-rollback` : retour en quelques secondes à une release précédente, sans rebuild, sans réseau. C'est le geste d'urgence.
- **Le code est mauvais** → `git revert <sha>` + push sur `main`. Le serveur reprendra ce code au cycle suivant (ou tout de suite avec `ft-deploy`). Jamais de force-push sur `main`.

**Il n'y a pas de rollback des données, par principe** : les sources amont font foi ; le site publie ce que l'open data officiel dit aujourd'hui. Si une source publie une donnée aberrante, le recours est de corriger ou désactiver le pipeline concerné (et de le documenter), pas de maquiller un état antérieur. Le serveur conserve tout de même deux générations compressées de la base — non contre la perte (elle se reconstruit par `make ingest`), mais précisément pour pouvoir revenir en arrière quand une source amont a publié un jeu corrompu, cas où la reconstruction ne ferait que réimporter la corruption.

## 6. Reconstruction totale depuis zéro

### Le projet, sur n'importe quelle machine

Prérequis : `python3.14`, Node.js ≥ 24, `make`, `git`.

```bash
git clone https://github.com/koutakou/france-transparence.git
cd france-transparence
make venv          # crée .venv (requests, duckdb, pytest)
make ingest        # reconstruit data/france.db — ~1 Go téléchargé
make test          # suite pytest complète (hors réseau : .venv/bin/pytest pipelines/tests -m 'not reseau')
make app-install   # npm install dans app/
make build-static  # export statique → app/out/ (FT_EXPORT=1, lit data/france.db)
make serve-static  # sert app/out/ sur http://localhost:3620/
```

Le build local produit le **même site que la production** : plus de `basePath`, le site vit à la racine. Pour publier ailleurs, poser `NEXT_PUBLIC_SITE_URL` (et `NEXT_PUBLIC_HEBERGEUR_*` pour les mentions légales) au build — aucune source n'est à modifier. Mode développement : `make dev` (même port 3620).

### Le serveur

Ce dépôt ne contient pas la configuration du serveur : elle vit sur la machine (nginx, unités systemd `ft-*`, scripts `/usr/local/bin/ft-*`, `/etc/france-transparence/`) et c'est **elle** qui est sauvegardée hors-site, chiffrée — le reste (site, export, `node_modules`, releases, cache `data/raw/`, base) est intégralement régénérable par `ft-deploy`. Procédure de restauration : `SAUVEGARDES.md` dans `/srv/france-transparence/doc/`, à exécuter depuis la machine qui détient la clé privée `age` — **jamais** depuis le serveur, qui ne détient que la clé publique. C'est ce qui fait qu'un root distant compromis ne peut pas relire les sauvegardes.

### Le dépôt GitHub

```bash
bash deploy/creer-repo-github.sh
```

Idempotent (chaque étape teste avant d'agir) : génère la clé SSH `~/.ssh/id_ed25519_ft_deploy` si absente et l'enregistre sur le compte, crée le dépôt public si absent, pose le remote et pousse `main`, crée le label `publication-echec`, active GitHub Pages en mode « GitHub Actions ». **Ce script ne met pas le site en ligne** : ce que Pages reçoit est la page de redirection de `pages-redirection/`, publiée par `pages-redirection.yml`.

## 7. Surveillance

- **Automatique, toutes les 5 minutes** : `ft-sonde` vérifie 10 points — point de santé, page d'accueil et son titre, jours restants sur le certificat, espace disque, inodes, cohérence du lien `current`, **âge des données générées** (c'est lui qui détecte qu'une reconstruction quotidienne a cessé de fonctionner), `nginx.service` actif, `ft-deploy.timer` actif, absence de plantages répétés de workers nginx. Chaque passage écrit une ligne dans `sonde.log`.
- **Quotidien, une commande** : `ft-etat` — révision servie, issue du dernier déploiement, fraîcheur, TLS, services, sauvegardes, disque, le tout recoupé entre plusieurs sources pour signaler un journal incomplet plutôt que de rassurer à tort.
- **Fraîcheur réelle des sources** : `ft-fraicheur` compare, pour chacune des 44 sources, la date de la donnée la plus récente en base (`meta_sources.date_donnees`) à un seuil calibré par source. C'est le complément indispensable de la sonde : le site peut être fraîchement régénéré chaque nuit alors qu'une source amont a cessé de publier depuis des semaines.
- **Alertes** : `ft-alerte` est le point d'extension unique — il écrit **toujours** dans le journal systemd en priorité `err` (`journalctl -t ft-alerte -p err`), puis pousse vers un webhook si l'un est configuré. Un échec du webhook n'est jamais remonté à l'appelant : le journal reste le canal de dernier recours.
- **Moniteur public de fraîcheur** : la page `/donnees` affiche la date réelle de chaque source — le healthcheck lisible par n'importe qui, sans accès au serveur.
- **CI** (`publication.yml`) : un run rouge hors proposition de fusion ouvre ou commente une issue `publication-echec`, qu'un cycle planifié vert referme.
  - *Destinataire* : toute issue d'alerte est **assignée au propriétaire du dépôt** et chacun de ses messages le **mentionne** (`deploy/tenir_issue.py`). Sans abonnement, sans assignation et sans mention, GitHub ne notifie personne : du 22/10 au 11/11/2026, vingt commentaires sont restés sans lecteur. L'abonnement au dépôt (Watch → Custom → Issues) reste recommandé : c'est un second canal, et le seul qui ne dépende pas de ce code.
  - *Lecture* : le titre est tenu à jour — « CI rouge depuis le JJ/MM (N jours) — aujourd'hui : `ingest-<source>` » ou le nom de l'étape — et le commentaire du jour donne le job, l'étape, la cible `make`, la première et la dernière ligne d'erreur (`deploy/diagnostic_ci.py`), et la cause du run rouge précédent : une panne qui dure se distingue d'une suite de pannes différentes.
  - *Relance* : un commentaire par run rouge ; au-delà de sept jours, une issue distincte `ci-rouge-persistant`, une par semaine, la nouvelle fermant l'ancienne.
  - *Sentinelles* (job `veiller`, à **chaque** cycle planifié, vert ou rouge) : une issue `redirections-301` (une 301 d'élu mène à un 404 ou masque une fiche servie) et une issue `cron-echeance` (à partir de quinze jours avant que GitHub ne désactive les workflows planifiés, faute de commit sur `main` depuis 60 jours). À partir du même seuil, le job réactive les deux workflows planifiés par l'API ; l'effet de cet appel sur l'échéance n'est pas documenté par GitHub, l'issue reste donc le signal. Ces deux issues ne sont relancées qu'une fois par semaine tant que leur constat ne change pas. Les deux contrôles sont indépendants l'un de l'autre, et un échec de `veiller` lui-même passe par l'issue `publication-echec`, comme celui de tout autre job.
- **Vigie externe du site** (`vigie.yml`, une fois par jour à 11:23 UTC, soit après le cycle du serveur été comme hiver) : elle lit le site **depuis l'extérieur** et tient deux issues assignées, qui se ferment d'elles-mêmes.
  - `site-fige` : `/api/meta.json` porte un `genere_le` de plus de 30 h, ou le site ne répond pas. Un commentaire par jour, relance distincte `site-fige-persistant` au-delà de sept jours. Conduite : `ft-etat` puis `deploiement.log` (§ 4).
  - `site-echeances` : certificat TLS à moins de 21 jours de son expiration, nom de domaine à moins de 60 jours (lu au RDAP du registre), `security.txt` dont le premier `Contact:` n'est pas une adresse de courriel ou qui expire dans moins de 30 jours. Relance hebdomadaire.
  - *Couleur du run* : rouge quand il y a quelque chose à lire ce jour-là — site figé ou injoignable, échéance signalée pour la première fois ou qui change. Une échéance déjà signalée est tenue par son issue et laisse le run vert : un run rouge de la vigie veut donc dire « site figé » ou « fait nouveau », jamais « rien de neuf ».
  - Seuils et raisons : `deploy/vigie_site.py`. Quatre lectures quotidiennes de ressources publiques, réessayées avant d'être dites injoignables, dans un budget commun qui borne l'ensemble à six minutes ; aucun visiteur observé.
  - *Si la vigie elle-même tombe* (délai dépassé, erreur) : une étape de secours tient quand même l'issue `site-fige`, sous le titre « La vigie n'a pas pu conclure sur l'état du site en ligne ». Ouvrir le site : s'il répond, c'est la vigie qui est en panne.
- **Qui peut écrire dans ces issues** : le dépôt est public, n'importe qui peut les commenter. L'état d'une alerte (ce qui décide d'une relance, et le « run rouge précédent » recopié dans le message suivant) n'est lu que dans les messages écrits par `github-actions` ; un commentaire tiers n'y change rien.
- **Le trou de couverture, à connaître** : la sonde interroge le site **depuis la machine elle-même**. Une panne de DNS, de routage ou de datacenter la laisse parfaitement satisfaite. La vigie externe ci-dessus comble ce trou une fois par jour, pas toutes les cinq minutes ; et elle partage GitHub avec la validation : si GitHub est en panne, ou les workflows planifiés désactivés, plus rien ne regarde le site du dehors. Une alerte émise par le serveur vers une boîte réellement lue reste nécessaire (`ft-alerte`, [../ACTIONS-HUMAINES.md](../ACTIONS-HUMAINES.md)).

## 8. Sécurité

- **En-têtes HTTP servis par nginx** — c'est ce que l'hébergement précédent ne permettait pas : `Strict-Transport-Security`, `Content-Security-Policy` (en en-tête, donc `frame-ancestors` réellement appliqué), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `Cross-Origin-Opener-Policy`, `Cross-Origin-Resource-Policy`. Redirection 301 HTTP→HTTPS, certificat renouvelé automatiquement (certbot, hook passant par `ft-nginx-reload` — sinon un certificat renouvelé pourrait n'être jamais pris en compte).
- **Aucun process applicatif exposé** : pas de Node en production, pas de base accessible depuis le réseau, pas de formulaire. La surface d'attaque du site se réduit à nginx servant des fichiers.
- **Dépôt public sans secret** — la règle à maintenir : aucun token, aucune clé, aucun `.env` commité. Les secrets d'exploitation vivent sur le serveur en `0600` (`/etc/france-transparence/`) et n'ont pas à être recopiés dans un document, un journal ou un ticket. La CI, elle, fonctionne avec le `GITHUB_TOKEN` automatique : lecture seule du dépôt pour les jobs qui exécutent les pipelines, les tests et `npm ci`, `issues: write` pour les seuls jobs d'alerte et la vigie (plus `actions: read` pour lire le journal du job tombé, et `actions: write` pour le seul job qui réactive les workflows planifiés), droits Pages pour le seul `pages-redirection.yml` — déclarés job par job.
- **Clé SSH de déploiement** `~/.ssh/id_ed25519_ft_deploy` : dédiée, sans passphrase — si la machine de travail est perdue ou compromise, révoquer la clé sur https://github.com/settings/keys. Le site continue de se publier tout seul : le serveur tire le dépôt, il ne dépend pas de cette clé.
- **Sauvegardes chiffrées hors-site** en clé publique `age` : la clé de déchiffrement ne vit jamais sur le serveur.
- **Aucune donnée visiteur collectée** : site 100 % statique, zéro cookie, zéro traceur, aucun compte, aucun formulaire. Les journaux nginx contiennent des adresses IP — donnée personnelle — traitées et documentées comme telles dans les pages légales du site.
