# 🖥️ CLI, shell et tests Hivemind

> CLI scriptable, shell interactif et scripts de test opérationnels pour
> Hivemind `1.7.2`.

🇬🇧 [English version](README.md)

---

## Prérequis

```bash
uv sync --dev
```

Variables d'environnement :

```bash
export MCP_URL=http://localhost:8080    # URL du serveur (via WAF)
export MCP_TOKEN=votre_token_secret     # Token d'authentification
```

---

## Articulation avec `/` et `/live`

| Surface          | Expose                                              | Notes                                                                                                                                                |
| ---------------- | --------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| `mcp_cli.py`     | **Commandes MCP et vue combinée du parcours mémoire**                      | Commandes Click + shell interactif. Ce README est la référence.                                                                                       |
| Web `/`     | Workflows sélectionnés via le proxy `POST /api/tool` | Console web authentifiée (cookie HttpOnly). Sections : Dashboard, Spaces, Space Detail, Consolidation, Audit, Access, et Outils opérateur (Backups, Maintenance). |
| Web `/live`      | Visualisation read-only des spaces / notes / bank   | Utilise des endpoints REST dédiés (`/api/spaces`, `/api/live/<id>`, `/api/bank/<id>`), PAS le protocole MCP.                                          |

La fixture figée du serveur MCP est la surface d'outils canonique. La CLI expose
des opérations directes, dont l'invitation de space et la requête long read-only, mais ne réplique pas
chaque outil MCP additif ni chaque alias de tier. **La parité est
directionnelle, pas bijective** : la console `/` sélectionne un
sous-ensemble de la surface pour les workflows opérateur (elle n'expose pas
`backup_download`, `space_export`, ni `admin_bulk_update_tokens`, qui restent
réservés à la CLI/MCP), et la CLI de son côté ne réplique pas chaque outil MCP
additif. `/live` est une UI read-only de confort ; ses capacités sont un
sous-ensemble de `live read`, `bank read`, `bank list` et `space info`.

---

### Parcours opérateur : `/` et CLI

Les deux surfaces lisent les mêmes états backend. Les groupes de commandes
Python sont `live` (SHORT), `bank` (MID) et `graph` (LONG) ; les alias de tier MCP
ne créent pas de groupes CLI `short`, `mid` ou `long`.

| Besoin | `/` | CLI Python / MCP |
| --- | --- | --- |
| Voir le travail du space | Space → Active work : lignes distinctes pour la consolidation, la compaction automatique, la compaction manuelle, l'ingestion documentaire et l'indexation des captures MID | `space status <id>` (sa vue humaine n'a pas de ligne de compaction manuelle) |
| Démarrer SHORT → MID | Start a consolidation, mes notes ou tous les agents selon permission | `bank consolidate <id> [--all-agents]` |
| Inspecter consolidation / compaction automatique | Détails du job, résultat de compaction distinct | `bank consolidation-status <job_id>` |
| Compacter manuellement | Check files for compaction, dry-run puis application confirmée. Active work affiche la requête en cours et son dernier résultat. | [Compaction manuelle du bank](#compaction-manuelle-du-bank). En authentification native, l’application met un job en file. |
| Inspecter MID → LONG | File des captures et flux de jobs d'indexation | `space status <id>` ; `graph job <id> <job_id> --archive` |
| Inspecter l'ingestion documentaire | Long memory → Ingestion jobs | `space status <id>` ; `graph job <id> <job_id>` |
| Envoyer un corpus documentaire | Aucun formulaire d'upload massif | CLI séparée `hivemind-ingest run` ou outil MCP `long_ingest_async` |
| Lire ontologie/documents ou annuler une ingestion | Panneaux Long memory et annulation confirmée | MCP `ontology_*`, `long_document_*`, `long_ingest_cancel` ; aucune commande Python dédiée |

Les dates humaines suivent le fuseau du navigateur dans `/`, celui de la
machine dans la CLI ; le JSON conserve UTC. Une mesure absente ne vaut ni zéro
ni succès. Le Portal peut lire le dernier résultat d'ingestion quand aucun job
n'est actif ; le statut combiné CLI liste les jobs running/queued et `graph job`
inspecte un identifiant connu. Les périmètres sont cohérents, sans promettre des
écrans ou historiques identiques. Les lectures CLI/MCP restent accessibles avec
un token read. Dans les versions 1.6.x, un token read utilise `/live` ; la ligne
1.7.0 ajoute une session Portal en lecture seule pour les tokens read (#598), et
`/live` reste disponible.

## CLI scriptable (Click)

Chaque opération listée ci-dessous correspond à une commande Click. Aide
complète : `uv run python scripts/mcp_cli.py --help` ou `... <group> --help`.

### System (3 outils)

```bash
uv run python scripts/mcp_cli.py health                              # Santé du service (probes S3 + LLM)
uv run python scripts/mcp_cli.py whoami                              # Identité du token courant
uv run python scripts/mcp_cli.py about                               # Version, capacités du service
```

### Space (11 outils MCP + une vue d'état combinée)

```bash
uv run python scripts/mcp_cli.py space list                          # Liste les spaces accessibles
uv run python scripts/mcp_cli.py space create my-proj -d "Desc" --rules-file RULES/live-mem.standard.memory.bank.md  # manage
uv run python scripts/mcp_cli.py space create my-proj -d "Desc" --display-name "Équipe Recherche"  # manage ; nom d'affichage optionnel
uv run python scripts/mcp_cli.py space invite my-proj sha256:<64-hex-minuscules>  # manage + accès ; ajout seul
uv run python scripts/mcp_cli.py space info my-proj                  # Détails (counts, owner, dates, queue summary)
uv run python scripts/mcp_cli.py space status my-proj                # Progression SHORT → MID → LONG et prochaine action
uv run python scripts/mcp_cli.py space rules my-proj                 # Rules Memory Bank de ce space
uv run python scripts/mcp_cli.py space summary my-proj               # Synthèse complète (rules + bank + notes counts)
uv run python scripts/mcp_cli.py space update my-proj -d "Nouv desc" # Modifie la description
uv run python scripts/mcp_cli.py space update my-proj -n "Équipe Recherche"  # Pose ou change le nom d'affichage ; -n "" l'efface
uv run python scripts/mcp_cli.py space update-rules my-proj -f rules.md  # Remplace les rules (manage)
uv run python scripts/mcp_cli.py space auto-consolidation my-proj --threshold 75  # manage; 0 disables, default inherits
uv run python scripts/mcp_cli.py space export my-proj                # Export tar.gz
uv run python scripts/mcp_cli.py space delete my-proj --confirm      # Irréversible ; retire tous les grants (manage)
uv run python scripts/mcp_cli.py space delete my-proj --confirm --recover-access-grants  # Ancienne suppression connue/interrompue seulement
```

Pour suivre la mémoire, commencez par `space status <id>`. La commande lit
`space_info` et `graph_status`, puis deux `long_ingest_list` bornés si la mémoire
LONG principale est joignable : notes SHORT en attente, job MID actif et dernier
résultat terminal avec phase/résultat de la compaction, file des captures et
jobs d'ingestion documentaire de la mémoire principale avec leur étape et
pourcentage. Si des captures sont en attente ou si le décompte est inconnu,
jusqu'à deux lectures bornées de `long_ingest_list` avec `archive=true`
montrent les jobs actifs/en file de la mémoire d'archive épinglée, séparément
des documents. La deuxième lecture est omise si la première échoue. L'absence
d'archive, une erreur de lecture ou une étape non rapportée sont indiquées
explicitement ;
l'heure de la plus ancienne capture en attente est affichée. L'historique des jobs est local
au processus ; une file
LONG vide ne prouve **pas** que chaque fichier MID actuel est indexé. Si des
notes doivent être consolidées, lancez `bank consolidate <id>` puis consultez
le job renvoyé avec `bank consolidation-status <job_id>` : la première réponse
ne fait que mettre le travail en file. `space status <id> --json` contient une
enveloppe avec les réponses d'origine (`ingest_running`/`ingest_queued` pour
les documents, `archive_ingest_running`/`archive_ingest_queued` pour les
captures, null si non lus), plus `recovery_required`, et conserve leurs
dates UTC. L'affichage humain utilise
le fuseau horaire de la machine CLI. Hivemind ne déclenche pas automatiquement
les consolidations SHORT.
La compaction MID automatique apparaît dans la phase `compacting` du job de
consolidation. En authentification native, l’application manuelle tourne dans
un job séparé.

Avant `space delete`, mettre en quiescence tous les writers et jobs de fond du
space. La CLI rend `status: partial` avec les compteurs exacts, clés échouées,
état du marker et action de recovery ; elle ne présente ni ne retente ce
résultat comme un succès. Une suppression réussie retire l'ID de toutes les
allowlists. Un préfixe vide avec scopes est préservé par défaut comme possible
pré-grant intentionnel ; `--recover-access-grants` est une recovery destructive
des seuls droits pour une ancienne suppression connue ou interrompue et
retourne `grants_cleaned`. Le `unsafe_recovery` Hivemind avancé reste une
procédure via client MCP, pas un flag CLI.

### Live notes (3 outils)

```bash
uv run python scripts/mcp_cli.py live note my-proj observation "Trouvé X"   # Append une note (agent = token)
uv run python scripts/mcp_cli.py live read my-proj                          # Liste les notes récentes non consolidées
uv run python scripts/mcp_cli.py live search my-proj "mot-clé"              # Recherche full-text dans les notes
```

### Bank (12 outils)

```bash
uv run python scripts/mcp_cli.py bank list my-proj                          # Liste les fichiers bank
uv run python scripts/mcp_cli.py bank read my-proj activeContext.md         # Lit un fichier bank
uv run python scripts/mcp_cli.py bank read-all my-proj                      # Lit toute la bank (démarrage agent)
uv run python scripts/mcp_cli.py bank consolidate my-proj                   # 🧠 Enfile une consolidation de ses propres notes (fire-and-forget)
uv run python scripts/mcp_cli.py bank consolidate my-proj --all-agents      # Scope global explicite (manage/admin)
uv run python scripts/mcp_cli.py bank consolidation-status <job_id>         # Check de statut manuel (NE PAS poller automatiquement)
uv run python scripts/mcp_cli.py bank consolidation-queues                  # Résumé des lanes sur tous les spaces accessibles
uv run python scripts/mcp_cli.py bank stale-spaces                          # Spaces ≥5 notes / plus ancienne ≥5 jours
uv run python scripts/mcp_cli.py bank stale-spaces --min-notes 10 --min-age-days 7 --consolidate  # Déclenche un bulk limité au caller
uv run python scripts/mcp_cli.py bank stale-spaces --consolidate --all-agents  # Bulk global explicite (manage/admin)
uv run python scripts/mcp_cli.py bank archive-retry my-proj PREIMAGE_ID      # Reprend une capture MID exacte en pause (manage)
uv run python scripts/mcp_cli.py bank repair my-proj                        # Dry-run (Unicode / préfixes parasites)
uv run python scripts/mcp_cli.py bank repair my-proj --apply                # Applique les fixes (manage)
uv run python scripts/mcp_cli.py bank write my-proj activeContext.md -f ./ctx.md   # Bypass LLM (manage)
uv run python scripts/mcp_cli.py bank delete my-proj progress.md --confirm  # Supprime fichier + doublons Unicode (manage)
```

#### Compaction manuelle du bank

En authentification native, le dry-run et l’application exigent une session
utilisateur Portal avec le droit `manage` sur le space. L’identifiant d’agent
MCP utilisé par défaut est refusé avec `auth17_commit_unqualified`.
L’application exige une route DirectLocal.

```bash
# Remplacez cette URL par l’origine HTTPS du Portal (sans chemin)
export MCP_URL=https://hivemind.example.com
uv run python scripts/mcp_cli.py login

# Examiner d’abord les fichiers (dry-run, tailles en octets UTF-8)
uv run python scripts/mcp_cli.py --user bank compact my-proj

# Appliquer après lecture du dry-run et afficher le reçu du job
uv run python scripts/mcp_cli.py --user bank compact my-proj --apply --json

# Remplacez JOB_ID par le job_id retourné et vérifiez-le explicitement
uv run python scripts/mcp_cli.py --user bank consolidation-status JOB_ID --json
```

Le reçu d’application indique l’état du job. Un job `queued` attend son
exécution et un job `running` est en cours. Vérifiez son état et son résultat
avant de relancer la commande.

En mode local (`HIVEMIND_AUTH=off`), utilisez le port publié sur la boucle
locale et passez un token vide pour ignorer les identifiants configurés.
L’application est synchrone et renvoie le rapport de compaction.

```bash
uv run python scripts/mcp_cli.py --url http://localhost:8080 --token '' bank compact my-proj
uv run python scripts/mcp_cli.py --url http://localhost:8080 --token '' bank compact my-proj --apply
```

### Tier long (6 outils + maintenance du binding local)

Pour un bootstrap MID explicite : la première `graph push` auto-bind
le space au runtime long embarqué — aucune étape `graph connect`.

```bash
uv run python scripts/mcp_cli.py graph push my-proj                         # Push bank → graphe (la 1re push auto-bind ; delete + re-ingest)
uv run python scripts/mcp_cli.py graph status my-proj                       # État connexion + stats graphe
uv run python scripts/mcp_cli.py graph job my-proj <job_id>                 # État, étape et progression rapportés du job
uv run python scripts/mcp_cli.py graph job my-proj <job_id> --archive       # Indexation des captures MID
uv run python scripts/mcp_cli.py graph query my-proj "déploiement" --limit 10  # Requête sémantique read-only
# Override avancé / diagnostic uniquement (moteur externe, ontologie non par défaut) :
uv run python scripts/mcp_cli.py graph connect my-proj <url> <token> <memory_id> [-o ontologie]
uv run python scripts/mcp_cli.py graph disconnect my-proj
# Valide/provisionne le Graph Memory embarqué, puis remplace l'override legacy.
# Le graphe distant reste intact ; aucun document n'est ingéré.
uv run python scripts/mcp_cli.py graph use-local my-proj
```

### Backup (5 outils)

```bash
uv run python scripts/mcp_cli.py backup create my-proj -d "avant migration"
uv run python scripts/mcp_cli.py backup create --all                        # Backup TOUS les spaces accessibles (admin)
uv run python scripts/mcp_cli.py backup list --space-id my-proj             # Liste les backups filtrés par space
uv run python scripts/mcp_cli.py backup download <backup_id>                # Télécharge l'archive
uv run python scripts/mcp_cli.py backup restore <backup_id> --confirm       # Restaure (space ne doit pas exister)
uv run python scripts/mcp_cli.py backup delete <backup_id> --confirm        # Permanent
```

### Délégation de tokens et cycle de vie admin (8 opérations)

```bash
uv run python scripts/mcp_cli.py token create agent-cline -p read,write --email cline@example.com
uv run python scripts/mcp_cli.py token list                                 # Liste les tokens (filtrable)
uv run python scripts/mcp_cli.py token update <hash> --add-spaces my-proj   # Mise à jour delta (add/remove spaces, perms, email)
uv run python scripts/mcp_cli.py token bulk-update --name-contains agent --add-spaces my-proj --confirm   # Mise à jour de masse
uv run python scripts/mcp_cli.py token revoke <hash>                        # Soft-revoke (préserve audit trail)
uv run python scripts/mcp_cli.py token delete <hash>                        # Hard-delete (admin)
uv run python scripts/mcp_cli.py token purge [--all] --confirm              # Purge les tokens revoked (ou --all)
uv run python scripts/mcp_cli.py gc --space-id my-proj --confirm            # Consolider les notes orphelines actuellement éligibles
uv run python scripts/mcp_cli.py gc --space-id my-proj                      # Suppression étape 1 : dry-run ; copier eligible_set_token
uv run python scripts/mcp_cli.py gc --space-id my-proj --confirm --delete-only --expected-eligible-set-token '<token>'  # Suppression étape 2 : destructive
```

`token create` route selon l'identité authentifiée, jamais selon le profil
cible. Un manager persistant non-admin passe par `token_create`, crée seulement
les profils `read`, `read,write` ou `read,write,manage` sans scope initial, puis
invite le hash canonique complet séparément. Un appelant admin/bootstrap passe
par `admin_create_token` pour tout profil cible et peut scoper initialement les
cibles non-admin. `--space-ids` est refusé pour une cible admin : v2 stocke
toujours `[]`, une promotion efface les scopes et un downgrade repart vide sauf
re-scope explicite dans le même update.

Les écritures GC ne s'exécutent que si chaque space candidat se résout en
`DIRECT_LOCAL` ; un état partagé, unsafe, resync-required ou corrompu est refusé
en fail-closed. La suppression n'est jamais un raccourci en une étape : la CLI
exige le token opaque du dry-run précédent et le serveur refuse toute dérive de
l'ensemble des clés éligibles. Avant de réessayer avec un nouveau dry-run,
inspectez le JSON pour `status: "partial"` et les comptes réels
traités/supprimés/échoués.

`admin_audit_recent` n'a volontairement **aucune commande CLI**. C'est un
outil MCP réservé aux admins, utilisé par la vue Audit de `/` ; pour un
accès brut, appelez-le via un client MCP. La section Admin de la CLI reste donc
limitée aux 8 commandes ci-dessus.

---

## Shell interactif

```bash
uv run python scripts/mcp_cli.py shell
```

Le shell offre :

- **Autocomplétion** (Tab) sur toutes les commandes et sous-commandes
- **Historique** persistant (`~/.hivemind_shell_history`)
- **Aide contextuelle** : `help`, `help <verbe>` (ex : `help bank`)
- **Affichage Rich** coloré (tables, panels, Markdown)
- **Flag `--json`** sur n'importe quelle commande pour sortie JSON brute

---

## 🧪 Scripts de test

### Preuve Docker du secret embarqué — `verify_embedded_secret_docker.sh`

Preuve Linux/Docker du cycle de vie du credential embarqué. Elle construit une image et un projet
Compose isolés, prouve la réparation d'un volume détenu par root avec les
profils de capabilities livrés, recrée le conteneur Hivemind et ne compare que
des empreintes SHA-256, puis vérifie les entrées refusées. Il n'écrase jamais un
`.env` existant et ne supprime que ses ressources propres.
Elle refuse également avant de toucher Docker lorsqu'un autre runner de test
est actif.

```bash
bash scripts/verify_embedded_secret_docker.sh
```

### Régression de validation des affirmations consolidées

Le LLM peut encore produire du contenu non étayé. La suite ciblée prouve le
prompt défensif et l'heuristique optionnelle d'affirmations non attribuées,
sans prétendre que ces mécanismes garantissent l'exactitude :

```bash
uv run pytest tests/test_issue17_validation.py
```

---

### Recette globale — `test_recette.py`

Script unifié avec **4 suites sélectionnables** :

```bash
uv run python scripts/test_recette.py --list                       # Liste les suites disponibles
uv run python scripts/test_recette.py --url http://localhost:8080  # TOUTES les suites
uv run python scripts/test_recette.py --suite recette              # Pipeline agent (7 tests)
uv run python scripts/test_recette.py --suite isolation            # Allowlist inter-spaces (18 tests)
uv run python scripts/test_recette.py --suite qualite              # Outils MCP (19 tests)
uv run python scripts/test_recette.py --suite recette,isolation    # Plusieurs suites
uv run python scripts/test_recette.py --suite isolation -v --step  # Pas-à-pas
uv run python scripts/test_recette.py --no-cleanup                 # Conserver les données
```

#### Suites disponibles

| Suite       | Tests | Description                                                                                                              |
| ----------- | ----- | ------------------------------------------------------------------------------------------------------------------------ |
| `recette`   | 7     | Pipeline complet : token → space → notes → consolidation LLM → bank → cleanup                                            |
| `isolation` | 18    | Mono-tenant : refus inter-spaces par allowlist, filtrage backup, read-only et grants de token                            |
| `qualite`   | 19    | Outils MCP : system, admin, space, live, bank, backup, GC                                                                |
| `graph`     | ~8    | Chemin override explicite `graph_connect` : connect, push, status, disconnect (sautée sans `--graph-url`/`--graph-token`)  |

```bash
# Suite graph — exerce le chemin override explicite graph_connect contre un
# moteur long fourni par l'opérateur ; sautée sans --graph-url / --graph-token
# (le chemin nominal embarqué ne demande aucun flag : graph push se lie tout seul)
uv run python scripts/test_recette.py --suite graph \
  --graph-url http://host.docker.internal:8080 \
  --graph-token TOKEN
```

> Lorsque Hivemind tourne dans Docker, utilisez `host.docker.internal` au lieu de `localhost` dans `--graph-url` pour un moteur qui tourne sur l'hôte.

## Options communes

| Option          | Description                                                                  |
| --------------- | ---------------------------------------------------------------------------- |
| `--url`         | URL du serveur Hivemind (défaut : `$MCP_URL` ou `http://localhost:8080`)     |
| `--token`       | Bootstrap key admin (défaut : `$ADMIN_BOOTSTRAP_KEY` ou `.env`)              |
| `--json` / `-j` | Sortie JSON brute sur n'importe quelle commande (bypasse Rich)               |
| `--suite`       | Suites à exécuter, séparées par virgules (défaut : toutes)                   |
| `--graph-url`   | URL Graph Memory (pour `--suite graph`)                                      |
| `--graph-token` | Token Graph Memory (pour `--suite graph`)                                    |
| `--step`        | Mode pas-à-pas (pause entre chaque étape)                                    |
| `--no-cleanup`  | Conserver les données après le test                                          |
| `-v`            | Affichage détaillé                                                           |
| `--list`        | Liste les suites disponibles et quitte                                       |

---

---

### Démonstrateur d'ingestion asynchrone — `test_async_ingest_e2e.py`

Il s'agit d'un exemple live d'appels de soumission, suivi, listing,
remplacement et annulation, pas d'un gate de validation de release.
Consultez ses options sans contacter de service :

```bash
uv run python scripts/test_async_ingest_e2e.py --help
```

L'exécution peut déclencher des appels d'inférence facturés et modifier le
space choisi. Utilisez uniquement une stack Docker Compose jetable avec le
profil `dev`, des credentials de test dédiés et un nouvel identifiant de space
inutilisé. Ne ciblez jamais un space client existant. Définissez délibérément
`MCP_URL` et `MCP_TOKEN` : sans token explicite, le script peut utiliser la clé
bootstrap locale.

Contrôles et limites des preuves :

- `long_ingest_async` retourne un accusé de lot ; les identifiants de jobs
  sont dans `items`. Une soumission ne prouve pas l'ingestion de chaque document.
- Le script vérifie le succès terminal de la première ingestion et du
  remplacement, mais ne prouve pas indépendamment l'atomicité entre datastores,
  le contenu conservé ou l'absence d'objets orphelins.
- La création doit retourner `created` pour l'identifiant exact demandé. Le
  script refuse les espaces existants déjà committés et les créations ambiguës ;
  il ne supprime aucun espace au préalable. Le backend peut reprendre un
  préfixe de bootstrap non committé s'il correspond exactement à la demande et
  satisfait ses contrôles de cycle de vie. `created` ne prouve donc pas que le
  préfixe de stockage était vide. Utilisez un nouvel identifiant de test. Le
  token d'accès reste masqué.
- Le listing doit contenir le premier job. L'annulation doit aboutir à
  `cancelled` ; une course avec la terminaison reste inconclusive. Le suivi est
  borné par une horloge monotone, appels inclus (`--max-wait`, 90 s par job).
- Le nettoyage suit uniquement les contrôles réussis, avec `confirm=True` et
  une réponse `deleted` correspondant au space. Échec ou ambiguïté = espace conservé
  (ou suppression incertaine) ; inspectez jobs et données avant une suppression
  opérateur explicite, après l'arrêt des writers. `--no-cleanup` conserve le space.
  Le script ne demande jamais `recover_access_grants` et accepte uniquement
  `deleted` : une réponse inattendue `grants_cleaned` reste donc inconclusive
  par prudence et requiert une inspection opérateur, même si les droits ont
  été nettoyés avec succès.

Ces contrôles ne prouvent ni la pagination exhaustive ni l'état des datastores.
Les tests ciblés dans `tests/test_long_ingest_async.py` et le
[contrat MCP](../docs/MCP_TOOLS_SPEC.md) décrivent le comportement pris en charge.

---

## Architecture

```
scripts/
├── mcp_cli.py                # Point d'entrée CLI Click + Shell interactif
├── test_recette.py           # 🧪 Recette globale (4 suites, ~44 tests)
├── test_async_ingest_e2e.py  # 🚀 Démonstrateur d'ingestion asynchrone
├── configure_dev_env.py      # Générateur local sûr de .env (refuse l'écrasement)
├── README.md                 # Documentation (Anglais)
├── README.fr.md              # Documentation (Français) ← Vous êtes ici
└── cli/
    ├── __init__.py           # Config (BASE_URL, TOKEN)
    ├── client.py             # MCPClient Streamable HTTP (SDK MCP)
    ├── commands.py           # Commandes Click (1 par outil MCP)
    ├── display.py            # Affichage Rich (tables, panels)
    └── shell.py              # Shell interactif (prompt_toolkit)
```

---

*CLI Hivemind — 1.7.2*
