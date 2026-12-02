<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/hivemind-mark-dark.svg">
  <img alt="Hivemind" src="assets/brand/hivemind-mark.svg" width="92" height="92">
</picture>

# hivemind

***La couche mémoire ouverte pour la conscience collective des agents.***

Service MCP open-source et vendor-neutral pour une mémoire d'agent à trois
horizons : `short` · `mid` · `long`.

Les agents de n'importe quel runtime MCP-compatible perçoivent le travail des
autres, héritent de ce qu'ils ont appris, et comprennent ensemble des projets
complexes.

[![protocole](https://img.shields.io/badge/protocole-MCP-00A7C7?style=flat-square)](#-concept)
[![version](https://img.shields.io/badge/version-1.7.0-9CA3AF?style=flat-square)](#-licence)
[![CI](https://github.com/Lesur-ai/hivemind/actions/workflows/ci.yml/badge.svg)](https://github.com/Lesur-ai/hivemind/actions/workflows/ci.yml)
[![licence](https://img.shields.io/badge/licence-Apache--2.0-111827?style=flat-square)](#-licence)
[![python](https://img.shields.io/badge/python-3.14-F59E0B?style=flat-square)](#-pr%C3%A9requis)

English · [README.md](README.md)

</div>

---

**Transport MCP (1.6.1).** Le cœur et le moteur LONG embarqué utilisent le même SDK MCP Python 2.3.0 (`MCPServer`). Les clients MCP compatibles conservent leurs noms d’outils et alias ; le protocole moderne est également servi. La CLI de maintenance Python et le pont LONG utilisent le transport Streamable HTTP du SDK 2. La configuration d’inférence, les banques et les données du graphe sont conservées ; reconstruire les deux images ensemble. Les requêtes MCP sont bornées à 75 Mio sur le transport, avec une limite de 50 Mio par document décodé.

**Contexte source LONG et sûreté des notes MID (1.6.3).** Chaque passage
renvoyé par `long_query` porte désormais les titres et introductions de sa
section source, rendus dans `rag_chunks[].text` ; les relations du graphe
indiquent leurs vraies extrémités `source`, `target` et leur `direction` au lieu
de `"?"`. Les passages indexés avant la 1.6.3 reçoivent à la lecture un contexte
borné issu de leurs originaux conservés, sans réingestion. La demande
d'occurrences temporelles au modèle d'extraction reste désactivée par défaut
(`TEMPORAL_OCCURRENCE_EXTRACTION`, expérimental). La consolidation MID ne
supprime plus de notes au profit de fichiers réduits à leur titre (#124).
Reconstruire les deux images ensemble ; les sauvegardes LONG des données 1.6.3
utilisent le format `1.1`, que la 1.6.2 ne restaure pas : sauvegarder avant la
mise à jour. Voir la [liste de mise à jour](docs/DEPLOYMENT.md#upgrade-to-163)
et les [notes de version](CHANGELOG.md#163--2026-10-19).

**Initialisation MID (1.6.2).** Cette version de maintenance permet de créer un
space standard sans fournir de règles. Dans `.env.example`, `DEFAULT_RULES_FILE`
pointe vers `RULES/live-mem.standard.memory.bank.md` ; une variable absente ou
vide utilise aussi ce fichier livré. La création prépare et vérifie six
documents MID vides avant de valider le space. La consolidation les remplit avec
le modèle de dialogue configuré et peut mettre à jour une table sous un H1 ou un
résumé compacté en conservant son titre et ses sous-sections. Une banque standard
intacte reste une cible Mesh vide admissible. Le modèle de banque est sélectionné
par le contenu des règles ; des règles personnalisées gardent leur structure,
même au chemin par défaut. Les spaces existants sont conservés. Reconstruire
l'image Hivemind lors de la mise à jour. La consolidation Anthropic native exige
un modèle prenant en charge les sorties structurées. Voir les
[notes de version](CHANGELOG.md#162--2026-10-12).

> **Correctifs de sécurité de la 1.5.3.** Hivemind 1.5.3 corrige les sept constats
> applicatifs de l'audit du code source du 16 septembre 2026 : frontières du
> stockage Graph, limites des requêtes et archives, et commandes issues du
> Markdown d'administration. Elle met aussi DOMPurify à jour en 3.4.15. Le
> [rapport de sécurité en anglais](docs/SECURITY_AUDIT_1.5.3.md) présente les
> vérifications et les travaux restants ; les
> [notes de version](CHANGELOG.md#153--2026-09-17) détaillent les corrections.

## 📋 Table des matières

- [Concept](#-concept)
- [Project Mesh](#project-mesh)
- [Ce que Hivemind ne revendique PAS (V1)](#-ce-que-hivemind-ne-revendique-pas-v1)
- [Architecture](#-architecture)
- [Prérequis](#-prérequis)
- [Installation](#-installation)
- [Configuration](#-configuration)
- [Démarrage rapide](#-démarrage-rapide)
- [Outils MCP](#-outils-mcp)
- [Tier long — ontologie / graphe de connaissances](#-tier-long--ontologie--graphe-de-connaissances)
- [Interface web](#-interface-web)
- [Intégration MCP](#-intégration-mcp)
- [CLI et shell](#-cli-et-shell)
- [Tests](#-tests)
- [Sécurité](#-sécurité)
- [Structure du projet](#-structure-du-projet)
- [Troubleshooting](#-troubleshooting)
- [Contribuer](#-contribuer)
- [Carte de la documentation](#-carte-de-la-documentation)

---

## 🎯 Concept

**Hivemind** est le service MCP (Model Context Protocol) open-source qui donne
aux agents IA une **mémoire partagée vendor-neutral sur trois horizons** —
`short`, `mid`, `long` — auxquels s'ajoute **Project Mesh**, sa feature de
synchronisation au niveau projet : plusieurs agents et équipes peuvent partager
un même space mémoire projet logique, et les administrateurs peuvent appairer
des instances via le flux Mesh Sync V1 depuis la console protégée par capacités
— voir [Project Mesh](#project-mesh) pour sa frontière full-mesh all-ACK exacte.

Hivemind transforme le contexte d'agent isolé en un space partagé où les
agents **perçoivent** ce que font les autres, **héritent** de ce qu'ils ont
appris, et **comprennent** ensemble des projets complexes.

Les fichiers mémoire Markdown sont une bonne primitive, mais seuls ils
deviennent des îlots : un agent écrit une `.md` bank, un autre agent ou
fournisseur démarre dans un contexte différent, et le porteur du projet
devient la couche d'intégration. Hivemind fait du **space** le propriétaire
de la mémoire, et non d'un assistant, IDE, fournisseur de modèle ou
historique de prompt particulier. Si vous passez d'un agent MCP-compatible à
un autre, le contexte projet accumulé reste dans votre stockage Hivemind et
votre périmètre de gouvernance.

### Les trois horizons de mémoire

| Horizon | Anciennement | Contenu | Moment révélateur |
| --- | --- | --- | --- |
| **`short`** | `live_*` | Notes live append-only : observations, décisions, todos — contexte de travail immédiat, visible dans tout le space. | **Percevoir** — un agent change de cap parce qu'il voit le travail en cours d'un autre. |
| **`mid`** | `bank_*` | La memory bank Markdown consolidée : rules, synthèse, contexte projet. La mémoire de travail structurée dont héritent les autres agents. | **Hériter** — un agent récupère une règle ou une méthode laissée par un autre agent, sans prompt manuel. |
| **`long`** | `graph_*` | Le tier ontologie / graphe de connaissances : rappel associatif dérivé, liens conceptuels construits par le processus collectif. | **Comprendre** — un agent retrouve des liens logiques à travers la connaissance collective. |

Les noms d'outils historiques `live_*` / `bank_*` / `graph_*` correspondent
un-à-un à `short_*` / `mid_*` / `long_*` et **restent appelables** comme
alias de compatibilité. Voir [Alias de compatibilité](#alias-de-compatibilité).

<a id="project-mesh"></a>

### Project Mesh

Au-delà d'un serveur unique, **Project Mesh** est la feature de
synchronisation au niveau projet de Hivemind. En V1, elle est livrée en deux
étages clairement séparés :

- **Disponible aujourd'hui — partage au niveau agent.** Plusieurs équipes,
  contributeurs open-source et flottes d'agents connectent leurs propres
  runtimes MCP-compatibles à un même `space_id` unifié sur un déploiement
  Hivemind — un space possède ses notes `short`, sa bank `mid`, sa projection
  `long` et son état de coordination Project Mesh.
- **Project Mesh est actif par défaut ; l'appairage d'instances reste une action
  explicite de l'administrateur.** Il est actif au démarrage, sauf si
  l'opérateur définit explicitement `HIVEMIND_MESH_ENABLED=false`. Deux
  administrateurs appairent une cible vierge en trois actions : créer une
  invitation opaque à usage unique (valable **3 600 secondes**), la coller puis
  l'accepter sur la cible, puis la vérifier et l'approuver à la source.
  L'échange pair signé réalise la transition de membership pending, l'import
  bootstrap borné, l'ACK final et l'activation ; une panne après mutation reste
  en recovery explicite, sans rollback silencieux. Ce workflow d'appairage V1
  provisionne exactement un **mesh à deux nœuds** depuis une source dont le
  space ne compte qu'un membre actif. Il refuse une source qui compte déjà plus
  d'un membre actif ; l'ajout d'un troisième nœud par ce workflow n'est pas
  supporté en V1. Après le bootstrap, les deux pairs opèrent symétriquement. Les
  opérateurs utilisent les routes `/` `#/mesh` protégées par capacité. Mesh
  reste une surface HTTP admin/pair : la découverte agent plafonnée à 24 outils
  et la surface MCP complète n'exposent **aucun outil MCP `mesh_*`**.

Mesh actif par défaut exige une identité Ed25519 complète, une URL HTTPS
publique et un nom d'affichage. Le démarrage échoue de manière fermée si l'une
de ces valeurs est absente ou invalide ; un déploiement volontairement non-Mesh
doit explicitement définir `HIVEMIND_MESH_ENABLED=false`.

Le cas d'usage est l'accélération du développement logiciel : plusieurs
contributeurs peuvent travailler en parallèle avec leurs propres agents
pendant que la mémoire partagée, la provenance et l'ordonnancement des
mutations restent à l'intérieur de la frontière projet. Voir
[`docs/PROJECT_MESH.md`](docs/PROJECT_MESH.md) pour
le vocabulaire canonique.

<!-- non-claims -->
> Le protocole **Mesh Sync V1** de Project Mesh est conservateur par design :
> **full-mesh all-ACK, pas quorum.** Voir
> [Ce que Hivemind ne revendique PAS (V1)](#-ce-que-hivemind-ne-revendique-pas-v1)
> pour la frontière exacte entre ce qui fonctionne aujourd'hui et ce qui
> relève de travaux ultérieurs.
<!-- /non-claims -->

### Propriété vendor-neutral

La promesse multi-agent de Hivemind est aussi une promesse multi-vendor :

| Sans Hivemind | Avec Hivemind |
| --- | --- |
| Les mémoires Markdown vivent comme des fichiers isolés à côté de chaque agent ou outil. | La mémoire `short`, `mid` et `long` vit dans un seul space Hivemind gouverné. |
| Changer d'agent implique souvent de re-prompter, copier le contexte, ou faire confiance à l'historique du vendor. | N'importe quel agent MCP-compatible peut lire et écrire via des tokens scopés. |
| La connaissance projet dérive dans des sessions vendor-spécifiques. | La mémoire persiste dans le stockage contrôlé par l'opérateur, protégeant continuité, propriété et IP projet. |

### Pourquoi trois horizons ?

Un seul niveau ne suffit jamais :

- `short` seul est **éphémère** — il défile à mesure que le projet avance.
- `long` seul est **trop lourd** pour des notes quotidiennes rapides.
- `mid` est le pont structuré : les agents **écrivent vite** (`short`),
  **consolident** dans une bank durable (`mid`), puis **capitalisent** la
  connaissance dans un graphe adossé à une ontologie (`long`).

Cette architecture de mémoire partagée suit le cadre multi-agent de
[Tran et al., 2025 — *Multi-Agent Collaboration Mechanisms: A Survey of LLMs*](https://arxiv.org/abs/2501.06322),
qui identifie un **environnement partagé** et une **mémoire partagée**
comme composants fondamentaux pour que des agents LLM se coordonnent au
lieu de fonctionner comme des algorithmes isolés.

---

## 🚫 Ce que Hivemind ne revendique PAS (V1)

Hivemind est positionné honnêtement. Les points suivants ne sont **pas**
le comportement actuel. Une phase ultérieure pourra revisiter chacun, mais
d'ici là ils ne sont pas implémentés et ne doivent pas être supposés.
Cette section est le miroir public de
[`docs/POSITIONING.md`](docs/POSITIONING.md), le
garde-fou canonique des non-revendications, et est encadrée par des
sentinelles HTML pour qu'un lint release-doc automatisé la détecte de manière
déterministe.

<!-- non-claims -->
Hivemind V1 ne revendique PAS :

- **le consensus par quorum** — Project Mesh V1 / Mesh Sync V1 est en
  full-mesh all-ACK, pas un runtime à quorum.
- **la topologie en hub** — il n'y a pas de hub central ; tous les peers
  sont équivalents sous Mesh Sync V1.
- **un master / leader permanent à l'exécution** — aucun nœud ne détient
  un leadership permanent, et il n'y a pas de chemin d'élection de leader.
- **la fusion CRDT offline-first** — Hivemind V1 n'est pas un système CRDT
  et ne tente pas de fusion sans conflit offline-first.
- **la fusion de deux spaces déjà peuplés** — la V1 ne fusionne pas deux
  spaces qui portent chacun déjà un état ; il n'y a pas de chemin de
  réconciliation entre deux spaces peuplés.
- **la consolidation collective parallèle** — la consolidation du tier
  `mid` est sérialisée par space ; il n'y a pas de consolidation
  collective parallèle entre agents.
- **le comportement multi-tenant** — l'allowlist `space_ids` par token
  est la **seule** primitive d'isolation. Il n'y a pas d'objet tenant,
  pas de row-level security, et pas d'isolation par bucket par tenant
  dans l'édition open-source. `space_ids` est une allowlist, **pas** une
  multi-tenance ; pour la tenancy, voir les
  [points d'extension downstream](docs/EXTENSION_POINTS.md) (ADR-0003).

De plus :

- **La mémoire `long` n'est jamais autoritaire.** Le tier `long`
  (ontologie / graphe de connaissances) est une **projection dérivée
  uniquement**. Il n'est jamais la source de validité de commit, de
  rollback, d'audit, de tombstones, de watermarks ou de recovery, et
  reste **hors du chemin de commit** (ADR-0010).
- **`backup_restore` sur un space Hivemind partagé est refusé par défaut,
  forçage-en-avant uniquement sur confirmation opérateur explicite.** La
  restauration **par-dessus** un space Hivemind partagé / unsafe / corrompu
  (détection read-only via `hive_status_label`, ADR-0008) est **refusée par
  défaut** ; un état critique corrompu, une `NodeIdentity` locale absente
  (nœud orphelin) ou un backup dont la `bank_version` est strictement
  supérieure au pointeur live sont tous refusés **fail-closed sans aucune
  mutation**. Avec `unsafe_recovery=True` confirmé par l'opérateur, le
  restore exécute la chorégraphie de forçage-en-avant champ-par-champ
  **ADR-0014 (Accepted)** : stage la bank du backup via
  `CommitRuntime`, force `membership_epoch` et `term` strictement vers
  `max(live, backup)+1`, unionne les tombstones live et backup, drop la
  queue en attente, purge `acks/`, prune `watermarks/` vers la
  `MembershipView` post-bump, publie un `BankCommit` forward via
  `assert_commit_allowed()` (point d'autorisation unique ADR-0011) à
  `pointer+1`, émet les events d'audit `UNSAFE_RECOVERY_RESTORED` +
  `RESYNC_REQUIRED` sous `{space}/_hivemind/events/`, et marque le nœud
  `HiveNodeStatus.RESYNC_REQUIRED` jusqu'à re-bootstrap. Voir le
  [guide public de migration et recovery](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.fr.md#restore-dun-space-project-mesh-existant)
  (ADR-0014). Pour
  le cas mono-instance, non partagé (`local_only` / `not_a_space`),
  `backup_restore` reste inchangé — passthrough byte-for-byte.
<!-- /non-claims -->

« Conscience collective » est un langage de positionnement, jamais une
revendication littérale — Hivemind ne revendique ni AGI, ni sentience,
ni conscience.

---

## 🏗️ Architecture

```
     Agent Cline        Agent Claude        Agent X
          │                   │                │
          └────────┬──────────┘                │
                   │                           │
                   ▼  Protocole MCP (Streamable HTTP)  ▼
          ┌────────────────────────────────────────┐
          │   WAF (Caddy + Coraza CRS)             │
          │   Rate Limiting • TLS • OWASP CRS      │
          └────────────┬───────────────────────────┘
                       │
          ┌────────────┴───────────────────┐
          │   Service MCP hivemind         │
          │   short · mid · long           │
          │   État Project Mesh            │
          │   Auth Bearer • consolidation  │
          └──────┬──────────┬──────┬───────┘
                 │          │      │
          ┌──────┴──┐  ┌────┴───┐  │
          │   S3    │  │  LLM   │  │  MCP Streamable HTTP
          │ stockage│  │ (consol│  │  (binding interne moteur long)
          │ durable │  │   mid) │  │
          └─────────┘  └────────┘  │
                       ┌───────────┴────────────┐
                       │  Moteur tier long      │
                       │  ontologie / graphe    │
                       │  (projection dérivée)  │
                       └────────────────────────┘
```

**Stack protocolaire** : S3 + LLM pour l'état autoritaire short/mid et
l'état Project Mesh.
**Produit Hivemind complet** : inclut le moteur obligatoire d'ontologie /
graphe de connaissances `long`, lié au space en interne. C'est une
**projection dérivée**, en dehors du chemin de commit — voir
[Tier long](#-tier-long--ontologie--graphe-de-connaissances).

> Le profil WAF et le runtime `long` embarqué sont livrés dans la stack
> compose par défaut ([docker-compose.yml](docker-compose.yml)) ; le backend
> S3 et le fournisseur LLM sont fournis par l'opérateur via `.env`. Les
> endpoints concrets montrés dans les exemples sont des exemples, pas des
> valeurs par défaut.

---

## 📦 Prérequis

- **Docker** >= 24.0 + **Docker Compose** >= 2.17.0 (`up --wait` est utilisé)
- **Python 3.14** et [`uv`](https://docs.astral.sh/uv/) (CLI/tests locaux)
- Un **stockage S3 externe** qui respecte les écritures conditionnelles
  (`If-None-Match` / `If-Match`), avec un bucket dédié à l'instance (Dell ECS,
  AWS, un MinIO que vous opérez…). Hivemind n'embarque aucun serveur S3, y
  compris en développement.
- Une paire de rôles **chat + embeddings** configurée pour la consolidation
  `mid`, l'extraction et les requêtes `long`. La matrice v1.4 couvre des rôles
  OpenAI-compatibles et le chat Anthropic natif avec embeddings séparés.
- Aucun backend graphe ni token graphe séparé : Graph Memory + Neo4j + Qdrant
  sont **embarqués dans la stack compose par défaut** (ADR-0019). Le runtime
  embarqué utilise néanmoins l'API LLM configurée pour l'ingestion et les
  requêtes long.

---

## 🚀 Installation

> Vous migrez depuis Live Memory + Graph Memory séparés vers un déploiement
> Hivemind unique ? Voir
> [`docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.fr.md`](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.fr.md)
> (EN : [`docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md`](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md)).
> Pour configurer les agents après migration, utilisez le guide canonique en
> anglais [`docs/AGENT_MEMORY_SETUP.md`](docs/AGENT_MEMORY_SETUP.md). Il impose
> notamment un nouveau token Hivemind distinct pour chaque identité agent.
>
> Le `docker compose up -d` par défaut démarre le produit Hivemind
> **complet** : WAF, service MCP Hivemind et runtime `long` embarqué
> (Graph Memory + Neo4j + Qdrant) sur le réseau Docker interne (ADR-0019).
> Un initialiseur ponctuel sans réseau prépare le volume de secrets, puis
> Hivemind crée/persiste et enregistre son credential interne scopé avant la
> readiness ; toute erreur de persistance ou révocation bloque le démarrage.
> Chaque space produit se lie automatiquement au moteur `long` embarqué à sa
> première écriture long (`long_push`) — aucun backend à provisionner à part
> et aucune étape de liaison manuelle.

### 1. Cloner le dépôt

```bash
git clone https://github.com/Lesur-ai/hivemind.git
cd hivemind
```

### 2. Créer un environnement local de développement

```bash
python scripts/configure_dev_env.py \
  --s3-endpoint-url https://s3.example.com --s3-bucket my-hivemind-dev \
  --s3-region eu-west-3 --s3-signature-mode sigv4 \
  --s3-credentials-file ~/.config/hivemind/s3-dev.credentials
```

Le helper crée `.env` en mode `0600` pour votre bucket S3 externe (endpoint,
bucket, région, mode de signature et paire de clés lue dans un fichier privé
`0600` contenant `S3_ACCESS_KEY_ID=` et `S3_SECRET_ACCESS_KEY=`), avec des
credentials bootstrap/Neo4j aléatoires et Mesh désactivé pour une évaluation
locale mono-nœud délibérée. Aucune valeur S3 par défaut n'existe. Il refuse
d'écraser un fichier existant et n'affiche jamais les secrets. Avant de tester `mid` ou `long`, configurez les
deux familles complètes `INFERENCE_CHAT_*` et `INFERENCE_EMBEDDING_*`. Les
déploiements 1.x existants peuvent conserver la famille unifiée `LLMAAS_*`,
mais les deux familles ne doivent jamais coexister. Suivez la matrice exacte à
quatre profils, la migration stricte des huit variables, le test de readiness
borné et la procédure identité/reindex dans le
[guide opérateur des fournisseurs](docs/INFERENCE_PROVIDER_PROFILES.md). En
production, copiez `.env.example`, fournissez votre S3 et vos secrets, et
configurez une identité Mesh complète. Un déploiement de production
volontairement non-Mesh doit définir explicitement `HIVEMIND_MESH_ENABLED=false`.

### 3a. Démarrage Docker (recommandé)

```bash
# Construire les images (aucun serveur S3 embarqué)
docker compose build
# Fresh installation or first upgrade from pre-OP1 only.
docker compose run --rm --no-deps hivemind-operational-init

# Démarrer la stack complète par défaut
# (WAF + initialiseur secret + Hivemind + Graph Memory embarqué + Neo4j + Qdrant)
docker compose up -d --wait

# Vérifier le statut
docker compose ps

# Health check
curl -s http://localhost:8080/health
```

Operational storage: provision once on a fresh install or the first pre-OP1
upgrade, with the same Compose configuration as Core. Ordinary restarts retain
and validate it. Never use initialization to recover a lost/corrupt volume; see
[the persistence contract](docs/OPERATIONAL_STORE.md).

### 3b. Démarrage local (développement)

Un démarrage direct sur l'hôte n'exécute pas l'initialiseur de volume Compose.
Définissez un `LONG_EMBEDDED_TOKEN` stable et non vide dans `.env`, notamment
sur macOS, ou configurez un chemin local Linux respectant le contrat
`0700`/`0600` décrit dans
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md#embedded-credential-lifecycle-and-repair).

```bash
# Créer l'environnement projet et installer les dépendances dev verrouillées
uv sync --locked --dev

# Lancer le serveur
uv run python -m live_mem
```

### 4. Utiliser la CLI fournie

```bash
uv run python scripts/mcp_cli.py --help
```

### 5. Tier `long` — embarqué et lié automatiquement

Le moteur obligatoire `long` d'ontologie / graphe de connaissances tourne
déjà : la stack compose par défaut (étape 3a) le démarre avec ses datastores
Neo4j et Qdrant, sur le réseau interne uniquement (ADR-0019). Chaque space
produit s'y lie automatiquement à sa première écriture long
(`long_push` / `graph_push`), en dérivant un `memory_id` déterministe du
`space_id` — **aucune étape de liaison manuelle**.

`graph_connect` / `long_connect` reste appelable comme **override avancé /
diagnostic uniquement** (ex. pointer temporairement un space vers une Graph
Memory externe historique pendant une migration, ou choisir une ontologie
non par défaut). Ce n'est jamais une étape d'installation requise.

### 6. Vérifier l'installation

```bash
# Health check via la CLI
uv run python scripts/mcp_cli.py health

# Ou test E2E complet (crée un space, écrit des notes, consolide)
uv run python scripts/test_recette.py

# Readiness du tier long : après la première long_push d'un space,
# graph_status / long_status rapporte le runtime embarqué comme connected
# (auto-bind, aucune étape manuelle).
```

### Ports exposés

| Service     | Port   | Description                                   |
| ----------- | ------ | --------------------------------------------- |
| **WAF**     | `8080` | Seul port exposé — Caddy WAF → MCP hivemind   |
| Serveur MCP | `8002` | Réseau Docker interne uniquement              |

---

## ⚙️ Configuration

Éditez `.env`. Toutes les variables sont documentées dans `.env.example`.

### Variables obligatoires

| Variable               | Description                       | Exemple                              |
| ---------------------- | --------------------------------- | ------------------------------------ |
| `S3_ENDPOINT_URL`      | URL du endpoint S3                | `https://s3.example.com`             |
| `S3_ACCESS_KEY_ID`     | Clé d'accès S3                    | `AKIA...`                            |
| `S3_SECRET_ACCESS_KEY` | Clé secrète S3                    | `wJal...`                            |
| `S3_BUCKET_NAME`       | Nom du bucket                     | `hivemind`                           |
| `S3_REGION_NAME`       | Région S3                         | `eu-west-1`                          |
| `INFERENCE_CHAT_*` | Famille chat complète : fournisseur, URL, clé, modèle exact, limites contexte/sortie | voir `.env.example` |
| `INFERENCE_EMBEDDING_*` | Famille embeddings complète : fournisseur, URL, clé, modèle exact et dimensions | voir `.env.example` |
| `ADMIN_BOOTSTRAP_KEY`  | Clé bootstrap admin (≥ 32 caractères aléatoires) | générée par `configure_dev_env.py` |

> Le préfixe de variables d'environnement `LLMAAS_*` est hérité de
> l'intégration LLM-as-a-Service amont et reste pleinement supporté sur toute
> la ligne 1.x comme profil unifié historique : un seul endpoint
> OpenAI-compatible pour les deux rôles, avec un avertissement de dépréciation
> journalisé une fois au démarrage.
> Les nouveaux déploiements utilisent les familles de rôles séparées
> `INFERENCE_CHAT_*` et `INFERENCE_EMBEDDING_*` pour
> configurer chat et embeddings indépendamment, y compris avec un fournisseur
> différent par rôle. Les deux familles ne doivent JAMAIS être mélangées :
> toute coexistence refuse le démarrage, sans repli champ par champ. Le service
> Hivemind et le runtime long embarqué résolvent les mêmes profils depuis le
> même fichier.
> Le `.env.example` 1.5.0 utilise `Qwen/Qwen3.8-27B-FP8` avec effort `low` ;
> ce profil de recette ne modifie pas le profil Cloud Temple v1.4 certifié
> nommé `Qwen/Qwen3.6-27B-FP8`. L'identité fournisseur, l'endpoint, le modèle et les
> dimensions participent à l'identité vectorielle. Toute dérive bloque les
> lectures/écritures jusqu'au `long_reindex` borné explicite ; voir le
> [guide opérateur](docs/INFERENCE_PROVIDER_PROFILES.md). Hivemind ne tronque,
> complète, adopte ni ne reconstruit jamais automatiquement les vecteurs.

### Runtime long embarqué (obligatoire, ADR-0019)

Le moteur `long` est livré dans la stack compose par défaut et se lie
automatiquement par space à la première écriture long — aucune valeur
opérateur `url` / `token` / `memory_id` à configurer. Ses réglages `.env` :

| Variable | Défaut | Description |
| -------- | ------ | ----------- |
| `NEO4J_PASSWORD` | _(requis)_ | Mot de passe du graph store Neo4j embarqué — la stack refuse de démarrer sans ; le premier caractère doit être alphanumérique (le helper de configuration le garantit) |
| `LONG_EMBEDDED_URL` | `http://graph-memory:8002` | URL réseau-interne du runtime long embarqué |
| `LONG_EMBEDDED_TOKEN` | _(vide = créé au démarrage)_ | Token scopé `read,write` local uniquement ; si vide, Hivemind le persiste atomiquement et l'enregistre avant la readiness, sans fallback volatil ni réactivation après révocation |

L'override par-space `graph_connect` / `long_connect` (url, token,
memory_id, ontology) est une échappatoire avancée / diagnostic uniquement —
ex. une Graph Memory externe historique pendant une migration — jamais une
exigence d'installation.

### Variables optionnelles — LLM (consolidation `mid`)

Le consolidateur `mid` utilise un LLM (API compatible OpenAI) pour
transformer les notes live `short` en bank `mid` structurée. Les défauts de la
table ci-dessous sont ceux du logiciel **sans réglage explicite**. Le
[`.env.example`](.env.example) impose le profil de recette : modèle
`Qwen/Qwen3.8-27B-FP8`, effort `low`, contexte `500000`, sortie `200000`,
température `0.6` et lots de `2` notes (défaut interne : `3`). Une mise à jour
ne remplace pas les valeurs de votre `.env`.

Les réservations de contexte et de sortie doivent correspondre au modèle et au
fournisseur réels : les valeurs de recette ne prouvent pas leurs capacités.
Gardez assez de place pour générer le catalogue ; découper l'entrée ne résout
pas une limite de sortie insuffisante. Qualifiez une copie représentative avant
de changer un profil existant.

**Changement de langue pour les spaces existants :** le modèle reçoit désormais
la consigne de rédiger la nouvelle prose de la bank et la synthèse résiduelle
en anglais, même si vos notes, vos règles et votre bank sont en français.
Les titres requis, termes exacts, identifiants, URL et citations sont conservés ;
le contenu non modifié n'est pas traduit uniquement pour changer sa langue.
Une bank française peut donc devenir bilingue au fil des mises à jour.
`CONSOLIDATION_LEGACY_FRENCH_PROMPTS` a été retiré : une valeur résiduelle est
ignorée et ne rétablit pas la génération en français. Sauvegardez et vérifiez
une copie représentative avant de mettre à jour un usage sensible à la langue.

| Variable                  | Défaut            | Description                     |
| ------------------------- | ----------------- | ------------------------------- |
| `LLMAAS_MODEL`            | `qwen3.5:27b`     | Nom du modèle LLM tel qu'exposé par le fournisseur |
| `LLMAAS_CONTEXT_WINDOW`   | `131072`          | Context window TOTAL du modèle (input + output combinés, en tokens) |
| `LLMAAS_MAX_TOKENS`       | `16384`           | Budget de SORTIE max par requête (en tokens). Doit rester **strictement inférieur** à `LLMAAS_CONTEXT_WINDOW`, sinon le démarrage échoue avec une erreur de configuration nommant les deux valeurs. Le consolidateur l'ajuste dynamiquement : `output = min(MAX_TOKENS, CONTEXT_WINDOW - input)` |
| `LLMAAS_TEMPERATURE`      | `0.3`             | Créativité du LLM (0.0 = déterministe, 1.0 = très créatif) |
| `LLMAAS_EFFORT` | _(non imposé)_ | `low`, `medium` ou `high` ; le modèle `.env.example` fixe `low`. Prioritaire sur l’alias `LLM_MODEL_EFFORT`. Avec les profils séparés : `INFERENCE_CHAT_EFFORT`, pris en charge par `openai` et `openai-compatible` |
| `PROXY_URL`               | _(aucun)_         | Proxy HTTP sortant (ex. `http://10.0.0.1:3128`). **Variable maison** (pas `HTTP_PROXY`) — injectée manuellement dans boto3 (S3) et httpx (appels LLM de consolidation, sondes de santé LLM légères de `/health` et `system_health`, et egress Internet du Graph Memory embarqué : appels LLM d'extraction/embeddings avec leurs sondes provider-health, S3 des documents, lectures S3 du token-store partagé). Le pont MCP interne Hivemind→graph-memory, Neo4j, Qdrant et les healthchecks locaux des conteneurs restent toujours directs. Un échec proxy échoue fermé — jamais de repli direct silencieux. |

Les retries de consolidation portent sur les erreurs chat `timeout`,
`rate_limited` et `unavailable`, avant les écritures du lot : trois nouvelles
tentatives au maximum, après 60, 120 et 300 secondes. Les logs du serveur indiquent
la cause, le délai et la reprise ; le job reste `running` en phase
`batch_retry_wait`. Le budget est partagé avec l’unique correction du modèle :
au plus quatre appels de génération principale, ou cinq avec cette correction.
Cela réduit les relances manuelles, mais chaque lot peut entraîner des appels
facturables supplémentaires et jusqu'à **2 h 38 min** d'appels principaux et
d'attentes avec le timeout par défaut de 1800 secondes, avant le travail
auxiliaire. Le verrou du space reste pris : les autres jobs du même space
attendent, et une compaction manuelle ou le GC peuvent refuser d'intervenir.
Les autres spaces gardent leur propre file. Voir les
[outils et métriques MCP](docs/MCP_TOOLS_SPEC.md) pour le budget détaillé.

La génération normale SHORT→MID avec un profil chat `openai-compatible` transmet
un JSON Schema pour le plan initial et son unique correction. Le serveur doit
prendre en charge cette sortie structurée ; un refus ne déclenche aucun repli
silencieux sans schéma et les notes du lot en échec restent disponibles.
La conformité au schéma porte sur la structure, pas sur l'exactitude du contenu :
le résultat passe toujours les contrôles stricts de parsing et de validation
avant écriture. Les autres identités de profils, la fusion de textes et la
compaction conservent leur mode de génération existant.

Chaque génération MID porte aussi un identifiant opaque nouveau : une nouvelle
tentative, une correction ou une relance du job envoie ainsi un corps de requête
différent au cache de réponses. Cela concerne consolidation, compaction et
maintenance MID. Une réponse contenant seulement du raisonnement reste une
erreur ; les diagnostics de cache ne la rendent pas exploitable. Voir les
[profils d'inférence](docs/INFERENCE_PROVIDER_PROFILES.md#mid-generation-freshness-and-response-cache-diagnostics)
pour le périmètre, les diagnostics et les limites propres au fournisseur.

Un job réussi attribue chaque note traitée à une intégration ou à un abandon
explicite avec motif ; les notes non traitées restent disponibles. Ce contrôle
porte sur les dispositions et les octets persistés, pas sur l'exhaustivité ou
l'exactitude du résumé produit par le modèle. Relisez les changements importants
et conservez les sources faisant autorité séparément. Une panne de stockage
peut laisser appliquées les premières écritures du même lot : la consolidation
normale n'a pas de rollback global du lot et conserve les notes sources du lot
en échec pour le diagnostic.

### Variables optionnelles — Consolidation et compaction

| Variable                  | Défaut            | Description                     |
| ------------------------- | ----------------- | ------------------------------- |
| `MCP_SERVER_PORT`         | `8002`            | Port d'écoute du serveur MCP    |
| `MCP_SERVER_DEBUG`        | `false`           | Logs détaillés ; les diagnostics terminaux de l'outil de compaction bank restent filtrés et n'exposent jamais source, prompt ou completion LLM |
| `CONSOLIDATION_TIMEOUT`   | `1800`            | Timeout par appel LLM (secondes) — borne contre un appel suspendu ; un modèle lent n'est pas une faute |
| `CONSOLIDATION_TRANSIENT_RETRIES` | `3`      | Nouvelles tentatives par lot après timeout ou indisponibilité temporaire du fournisseur : `0..3`, attentes de 60, 120 puis 300 secondes ; `0` désactive ces retries |
| `CONSOLIDATION_MAX_NOTES` | `200`             | Plafond des sélections exactes du GC uniquement |
| `CONSOLIDATION_BATCH_SIZE`| `3`               | Notes par batch LLM (petit = précis, grand = plus rapide) |
| `CONSOLIDATION_COOLDOWN_SECONDS` | `60`      | Cooldown anti-spam par space pour `bank_consolidate` (`0` désactive) |
| `CONSOLIDATION_VALIDATION_ENABLED` | `false` | Vérification optionnelle post-consolidation des claims non sourcés |
| `CONSOLIDATION_VALIDATION_MAX_EXAMPLES` | `20` | Nombre max d'exemples retournés par la validation |
| `MID_AUTO_COMPACT` | `true` | Passe de compaction après consolidation en file réussie ayant traité des notes ; DirectLocal uniquement |
| `MID_AUTO_ARCHIVE` | `true` | Transfert des captures MID vers LONG ; `false` suspend sans supprimer les captures ni la file |
| `MID_AUTO_ARCHIVE_SPACES` | non défini | Liste JSON d'identifiants de spaces exacts admis au transfert ; non défini = tous, `[]` = aucun ; `MID_AUTO_ARCHIVE=false` reste prioritaire ; les captures exclues restent en attente |
| `BANK_FILE_MAX_SIZE`      | `35000`           | Seuil par fichier bank en octets UTF-8 persistés, utilisé pour le signalement et la sélection des fichiers à compacter. Jamais un plafond dur |
| ~~`COMPACT_THRESHOLD`~~   | retiré            | N'admettait que l'auto-compaction, supprimée ; une valeur résiduelle est ignorée. Ancien texte : signal agrégé de pression de contexte ; nombre fini dans `(0, 1]` (0.6 = bank > 60% du budget). Les plans restent soumis aux gardes par fichier et de contexte |
| `RESPONSE_MAX_BYTES`      | `524288`          | Taille max des réponses non-MCP avant troncature |
| `API_TOOL_MAX_BODY_BYTES` | `1048576`         | Taille max du corps accepté par `/api/tool` |
| `ADMIN_AUDIT_RING_SIZE`   | `500`             | Capacité par instance du buffer d'audit console/auth en mémoire ; validée dans `1..500` au démarrage |

---

## ▶️ Démarrage rapide

Voici le parcours local copiable. Il utilise des secrets locaux générés, votre
bucket S3 externe et le credential bootstrap uniquement pour l'évaluation
initiale. Avant
`mid`, configurez dans `.env` l'URL, la clé, l'identifiant exact du modèle
chat, celui du modèle embeddings et la dimension retournée ; sur ce chemin
legacy unifié le fournisseur doit exposer `/chat/completions` et `/embeddings`
(avec les familles `INFERENCE_*` séparées, l'exigence est par rôle). `short` n'a pas besoin de
LLM. Le runtime `long` embarqué démarre avec la stack et s'auto-lie à sa
première écriture, mais l'ingestion et la requête sémantique long utilisent
également ce fournisseur.

```bash
# 1. Cloner le dépôt
git clone https://github.com/Lesur-ai/hivemind.git
cd hivemind

# 2. Créer le .env de votre bucket S3 externe et installer la CLI verrouillée
python scripts/configure_dev_env.py \
  --s3-endpoint-url https://s3.example.com --s3-bucket my-hivemind-dev \
  --s3-region eu-west-3 --s3-signature-mode sigv4 \
  --s3-credentials-file ~/.config/hivemind/s3-dev.credentials
uv sync --locked --dev

# 3. Démarrer WAF + Hivemind + runtime long embarqué
docker compose build
# Fresh installation or first upgrade from pre-OP1 only; retain this volume.
docker compose run --rm --no-deps hivemind-operational-init
docker compose up -d --wait
docker compose ps
docker compose logs hivemind --tail 50

# 4. Pointer la CLI sur le WAF et vérifier le credential bootstrap généré
export MCP_URL=http://localhost:8080
export MCP_TOKEN="$(sed -n 's/^ADMIN_BOOTSTRAP_KEY=//p' .env)"
uv run python scripts/mcp_cli.py health --json
uv run python scripts/mcp_cli.py whoami --json

# 5. Créer un space depuis les rules standard livrées
uv run python scripts/mcp_cli.py space create hivemind-demo \
  --description "Space de démo quickstart" \
  --rules-file RULES/live-mem.standard.memory.bank.md

# 6. short — écrire puis lire une vraie note
uv run python scripts/mcp_cli.py live note hivemind-demo observation "hello short"
uv run python scripts/mcp_cli.py live read hivemind-demo

# 7. mid — nécessite la configuration LLMAAS fournisseur/modèles complète
# Retour immédiat avec status running|queued et un job_id.
uv run python scripts/mcp_cli.py bank consolidate hivemind-demo --json
```

Arrêtez-vous après cet accusé. Ce quickstart opérateur demande explicitement des
contrôles manuels déclenchés par l'opérateur ; un agent de routine doit rendre
la main sans polling. Collez le `job_id` retourné seulement au moment choisi
pour vérifier :

```bash
JOB_ID="coller-le-job-id-retourné"
uv run python scripts/mcp_cli.py bank consolidation-status "$JOB_ID" --json
```

Ne continuez que si cette réponse indique l'état terminal de premier niveau
`"status": "succeeded"`. Si elle indique encore `running` ou `queued`,
arrêtez-vous et ne revérifiez qu'ultérieurement, à un moment choisi —
n'automatisez pas de boucle. Une réponse `failed`, `not_found` ou en erreur fait
échouer le quickstart : diagnostiquez-la avant de lire la bank ou de pousser la
mémoire long.

```bash
# 8. Vérifier le résultat mid terminé et les quatre flux de travail
uv run python scripts/mcp_cli.py bank read-all hivemind-demo --json
uv run python scripts/mcp_cli.py space status hivemind-demo

# 9. Bootstrap explicite des fichiers MID éligibles, distinct des archives automatiques.
# Nécessite aussi le modèle embeddings et sa dimension configurés.
uv run python scripts/mcp_cli.py graph push hivemind-demo --json
uv run python scripts/mcp_cli.py graph status hivemind-demo --json
uv run python scripts/mcp_cli.py graph query hivemind-demo "hello" --json

# Ne plus exposer la clé bootstrap aux processus enfants après l'évaluation.
unset MCP_TOKEN
```

Pour tout déploiement persistant, créez un manager dédié et un token
`read,write` distinct par agent, invitez chaque token au space, puis cessez
d'utiliser le credential bootstrap. La procédure exacte figure dans
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md#quickstart-dev).

Les noms d'outils historiques `live_*` / `bank_*` / `graph_*` restent
appelables comme alias de compatibilité — voir
[Alias de compatibilité](#alias-de-compatibilité).

Voir [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) et
[`docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md`](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md)
pour les détails opérateur complets.

---

## Roadmap — livraisons prévues

Les fonctions prévues ne sont disponibles qu'à la sortie de leur version ; la
ligne de développement 1.7.0 ne les ajoute pas aux versions 1.6.x. Décision du
7 octobre 2026, amendée par les décisions 1.8.0 ci-dessous :

| Cible | Périmètre prévu |
| --- | --- |
| **1.7.0** | Support de l'ontologie automatique pour l'ingestion documentaire ; onboarding et intégrations d'agents optionnels ; suites Portal pour l'accès en lecture, le diff et les gardes de sauvegarde des rules, la confirmation des droits d'accès, le parcours d'enrollment Mesh et l'inspection LONG. |
| **1.8.0** | Provisioning SCIM et qualification ; mises à niveau sans interruption en mode standalone ; intégration de sauvegarde externe Plakar avec capture cohérente et restauration protégée par Hivemind. Travaux prévus, sans garantie de livraison déjà acquise. |
| **V2** | Préparation amont Office/PDF ; connecteur Pocket AI ; évolution du graphe, des ontologies et des faits ; support Mesh pour MID, LONG et ontologies. |

Les décisions de périmètre d'octobre remplacent l'ancienne annulation de la
1.8.0. L'intégration Plakar cible la **1.8.0** (29 octobre) ; Hivemind n'ajoute
pas de scheduler interne. Community utilise un ordonnanceur système externe ;
un profil Control Plane nécessite sa propre qualification. Aucune date de
livraison ni version plus précise n'est engagée pour V2. Cela change les
cibles, pas le comportement
existant : les captures MID utilisent l'ontologie automatique depuis la 1.6.0,
les suivantes réutilisent le catalogue gelé, et les documents gardent leur choix.

## 🔧 Outils MCP

Hivemind expose l'ensemble canonique documenté dans
[tests/fixtures/tool_surface.json](tests/fixtures/tool_surface.json)
(**97 noms enregistrés = 84 enregistrements directs + 13 alias de tier**,
totaux suivis par la fixture de surface) via le protocole MCP
(Streamable HTTP) : outils historiques + alias canoniques de tier
`short_*`/`mid_*`/`long_*` (les deux jeux restent appelables). Les tiers `short`/`mid`/`long`
portent la grammaire publique ; `space_*`, `token_*`, `system_*`, `backup_*` et
`admin_*` sont **transverses** et conservent leurs noms. Il existe 71 outils
directs sans alias ; les 13 alias de tier restent inchangés. Voir le mapping
stable dans
[`docs/TOOL_MAPPING.md`](docs/TOOL_MAPPING.md)
pour le mapping canonique par outil et
[`docs/MCP_TOOLS_SPEC.md`](docs/MCP_TOOLS_SPEC.md)
pour la spécification complète.

### System

| Outil           | Paramètres | Description                                              |
| --------------- | ---------- | -------------------------------------------------------- |
| `system_health` | —          | Statut de santé (S3, LLM, nombre de spaces)              |
| `inference_self_test` | —    | Test borné caché de readiness chat/embeddings, réservé à **manage** |
| `system_whoami` | —          | Identité du token courant (nom, permissions, spaces)     |
| `system_about`  | —          | Identité du service (version, outils, capacités)         |

### Space

| Outil                | Paramètres                                   | Description                                                  |
| -------------------- | -------------------------------------------- | ------------------------------------------------------------ |
| `space_create`       | `space_id`, `description`, `rules?`, `owner?` | **manage** : crée un space ; `_meta.json` commité en dernier et manager persistant auto-invité |
| `space_update`       | `space_id`, `description?`, `owner?`         | Met à jour la description et/ou l'owner                      |
| `space_update_rules` | `space_id`, `rules`                          | Met à jour les rules du space (manage)                        |
| `space_list`         | `include_counts` (bool, défaut `true`), `limit?`, `cursor?`, `query?`, `owners?`, `sort?`, `order?`, `include_long?` | Liste les spaces accessibles et leurs métadonnées ; `false` évite les comptages SHORT/MID |
| `space_info`         | `space_id`                                   | Infos détaillées (notes, bank, consolidation)                |
| `space_rules`        | `space_id`                                   | Lit les rules courantes du space                             |
| `space_summary`      | `space_id`                                   | Résumé complet : rules + bank + stats (démarrage agent)      |
| `space_export`       | `space_id`                                   | Export tar.gz en base64                                      |
| `space_delete`       | `space_id`, `confirm`, `unsafe_recovery?`, `recover_access_grants?` | Supprime le space et ses grants d'allowlist token (irréversible, manage ; flags avancés pour recovery Hivemind partagé/unsafe classifiable ou nettoyage des grants d'un space dont la suppression antérieure est connue) |
| `space_invite_token` | `space_id`, `token_hash`                     | **manage + accès** : hash canonique exact, add-only/idempotent ; distinct de l'enrollment Project Mesh |

`space_list` retourne aussi `last_consolidation`, `consolidation_count` et
`total_notes_processed` pour chaque space accessible. Ces deux compteurs sont
cumulatifs ; ils ne décrivent pas la dernière consolidation. Avec
`include_counts=false`, les comptages de notes SHORT et de fichiers MID sont
omis, tout en conservant les métadonnées et le filtrage du token courant.

La pagination est optionnelle : fournir `limit` (1–100, défaut 50), `cursor`,
`query`, `owners` (jusqu’à 20 valeurs exactes), `sort` (`name`, `owner`,
`created_at`, `last_consolidation`) ou `order` (`asc`, `desc`) l’active.
La recherche porte sur nom, description et owner sans distinction de casse.
Les permissions sont filtrées avant `total` et la page. `owner_options` donne
les owners visibles correspondant à la recherche, avec leurs nombres, sans
appliquer le filtre `owners` (plafond 200, `owner_options_truncated`).
Seuls les spaces de la page sont comptés en SHORT/MID ; toutes les métadonnées
autorisées restent lues. `next_cursor` vaut `null` en fin de liste. Le curseur
signé expire après une heure ou un redémarrage ; autre jeton, portée ou filtres,
ancre modifiée/supprimée ou curseur altéré donnent `cursor_invalid` : recommencer
au début. La liste reste courante, sans instantané entre les pages.
Sans ces nouveaux paramètres, le contrat historique reste inchangé.

Avec `include_long=true` et au moins une option de pagination, chaque space
renvoyé contient `long` : `state`, `documents`, `as_of` (heure UTC de lecture ou
de tentative) et `reason`. Les états sont `known` (zéro compris), `unknown`
(compteur absent ou invalide), `not_connected` et `unavailable`. Seul `known`
porte un nombre ; les autres portent `null`. La lecture Graph reste bornée à
la page, regroupée par destination et identité, avec au plus quatre sessions
simultanées et un budget LONG global de trois secondes. Une panne conserve les
autres colonnes. Le compte inclut les miroirs MID et documents ingérés dans la
mémoire principale, mais pas les archives MID séparées. Graph ne distingue pas
une mémoire supprimée d’une mémoire vide. Le champ `reason` reste diagnostique :
`error` peut aussi couvrir une panne réseau ou un timeout retourné par le client Graph ; il ne prouve pas la
joignabilité du service. Cette donnée dérivée sert uniquement
à l’affichage, jamais au protocole. Sans cette option (défaut `false`), aucun
champ ni appel LONG n’est ajouté. Voir le [contrat API](docs/MCP_TOOLS_SPEC.md#space_list-).

### Token

| Outil | Paramètres | Description |
| --- | --- | --- |
| `token_create` | `name`, `permissions`, `expires_in_days?`, `email?` | **manage** : crée un token `read`, `read,write` ou `read,write,manage` avec `space_ids: []` ; secret + hash complet affichés une fois |

`manage` est un rôle de provisioning transitif et de confiance élevée. Tout
manager peut créer de nouveaux spaces globalement, même avec une allowlist vide,
et créer d'autres managers. L'allowlist borne l'accès et les invitations aux
spaces existants, pas `space_create`. Le cycle de vie global des tokens reste
admin uniquement.

La réutilisation d'identité est fail-closed : toute référence persistée vers un
identifiant absent ou partiellement préparé — y compris sur un admin, le manager
créateur ou des tokens révoqués/expirés — bloque `space_create`. Une
`space_delete` réussie supprime/reprobe le payload, retire `_meta.json` en
dernier, puis retire ce `space_id` de toutes les allowlists et confirme zéro
référence avant de retourner `deleted`. Un préfixe vide avec des scopes retourne
`not_found` sans mutation par défaut, car il peut s'agir de pré-grants
intentionnels. Pour une ancienne suppression connue ou interrompue seulement,
`recover_access_grants=True` termine le nettoyage et retourne
`grants_cleaned`, jamais `deleted`. L'opérateur doit toujours mettre en
quiescence toutes les mutations et tâches de fond du space : le verrou lifecycle
n'est pas une barrière universelle. Une suppression `partial` exige une
recovery, maintient le blocage de réutilisation et n'est jamais un succès. Un
grant concurrent ou ultérieur peut réintroduire la barrière fail-closed et doit
être résolu explicitement.

### `short` — notes live (historiquement `live_*`)

| Outil         | Paramètres                                  | Description                                                                                                                |
| ------------- | ------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| `live_note`   | `space_id`, `category`, `content`, `tags?`  | Écrit une note horodatée (agent = nom du token). Catégories : observation, decision, todo, insight, question, progress, issue |
| `live_read`   | `space_id`, `limit?`, `category?`, `agent?` | Lit les notes live (filtres optionnels)                                                                                    |
| `live_search` | `space_id`, `query`, `limit?`               | Recherche full-text dans les notes                                                                                         |

### `mid` — memory bank (historiquement `bank_*`)

| Outil                       | Paramètres                        | Description                                                                                                       |
| --------------------------- | --------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `bank_read`                 | `space_id`, `filename`            | Lit un fichier bank (supporte les sous-dossiers)                                                                  |
| `bank_read_all`             | `space_id`                        | Lit toute la bank en une requête (démarrage agent)                                                                |
| `bank_list`                 | `space_id`                        | Liste les fichiers bank avec chemins relatifs (sans contenu)                                                      |
| `bank_consolidate`          | `space_id`, `agent?`              | Enfile une consolidation LLM async. `agent` omis/null = caller ; `agent=""` explicite = tous les agents (manage/admin). Appeler une seule fois ; ne pas surveiller/poller sauf demande explicite |
| `bank_consolidation_status` | `job_id`                          | Check de statut manuel uniquement pour un job retourné par `bank_consolidate`                                     |
| `bank_consolidation_queues` | `space_ids?`                      | Résumé read-only des files de consolidation par space                                                             |
| `bank_stale_spaces`         | `min_notes?=5`, `min_age_days?=5`, `space_ids?` | Liste les spaces avec ≥N notes non consolidées dont la plus ancienne a ≥D jours (supervision)        |
| `bank_compact`              | `space_id`, `dry_run?`            | Compacte les fichiers bank surdimensionnés via LLM, tailles en octets UTF-8. `dry_run=True` par défaut (**manage**) ; apply DirectLocal seulement |
| `bank_repair`               | `space_id`, `dry_run?`            | Répare les noms de fichiers corrompus (Unicode, préfixes parasites). `dry_run=True` par défaut (**manage**)       |
| `bank_write`                | `space_id`, `filename`, `content` | Écrit/remplace un fichier bank directement — contourne la consolidation LLM (**manage**)                         |
| `bank_delete`               | `space_id`, `filename`, `confirm?=False` | Supprime un fichier bank et ses doublons Unicode (**manage**, irréversible) ; `confirm=True` est requis |

En 1.6.0, compaction et transfert des archives MID vers LONG sont activés par
défaut. Après une consolidation en file réussie ayant traité des notes, le
serveur lance une seule passe du compacteur existant, sous le même verrou, sur
les fichiers dépassant `BANK_FILE_MAX_SIZE`. `MID_AUTO_COMPACT=false` désactive
cette passe ; `MID_AUTO_ARCHIVE=false` suspend le transfert en conservant les
captures et la file pour une reprise ultérieure. Ces deux paramètres serveur
indépendants sont chargés au démarrage. L'action manuelle `bank_compact` reste
disponible avec la permission `manage`. Les routes partagées ou non sûres restent
exclues. Une écriture MID directe ou un job sans notes ne déclenche pas de passe.
La consolidation elle-même doit encore être demandée via `mid_consolidate` :
l'accumulation de notes ne la déclenche pas. Un run normal sélectionne toutes
les notes éligibles de la portée de l'appelant et traite cette sélection fixe
par petits lots. `CONSOLIDATION_BATCH_SIZE` borne chaque requête LLM ; les
bornes techniques de stockage et d'inférence restent en place.
`CONSOLIDATION_MAX_NOTES` (défaut `200`) ne borne plus que les sélections exactes
du GC, dont le reliquat reste en SHORT. Aucun ordonnanceur de cycles n'est ajouté.

La compaction manuelle apparaît dans **Consolidation → In progress**, dans
**Space → Active work** et dans **Operator tools → Operations**. Le Portal
montre son heure de début, son état en cours sans pourcentage, puis son dernier
résultat avec les éventuelles consignes de récupération. L'appel `bank_compact`
attend toujours la fin ; les simulations et appels refusés ne créent pas de job.
Le suivi est borné, en mémoire du serveur, perdu au redémarrage et distinct de
la file de consolidation et de sa compaction automatique.

La consolidation SHORT reste déclenchée explicitement. Dans la CLI Python,
`space status <id>` correspond à **Space → Active work** dans `/` :
consolidation, phase de compaction automatique, captures MID en attente de LONG
et ingestion documentaire ; `/` affiche aussi la compaction manuelle en
cours et son dernier résultat. Les états restent distincts ; un succès de
consolidation ne prouve pas que LONG est indexé.

`/` et `scripts/mcp_cli.py` affichent ces réglages, les captures en attente
et les erreurs via `long_status`. Le résultat horodaté `auto_compaction` reste
distinct de la consolidation réussie ; cet historique de jobs reste en mémoire
du processus. Une file vide ne prouve pas que tous les fichiers MID courants sont
indexés. Le graphe documentaire affiché est distinct des archives MID.
Un fichier peut rester au-dessus du seuil et être compacté lors d'une
consolidation ultérieure. Chaque tentative peut conserver une sauvegarde complète
du space et une capture LONG distincte ; cette version n'ajoute ni déduplication
entre captures ni politique de rétention.

**Reprendre une archive MID en pause (1.6.1).** L'admission ou le suivi d'un
job ne remet plus les compteurs d'échec à zéro : il faut une preuve documentaire
avec SHA vérifié, ou une reprise opérateur contrôlée. Trois cycles
`invalid_output` mettent la capture en pause. Un dernier `inference_timeout`
la met aussi en pause après au moins trois cycles échoués non résolus ; ces
cycles ne sont pas nécessairement tous des timeouts. Les erreurs de limitation
de débit ou d'indisponibilité gardent leur délai croissant borné. Les sources et
appels de construction déjà admis restent conservés, même après redémarrage.

Dans `long_status.mid_archive_projection`, `blocked` compte les captures en
pause ; `error`, `failures`, `next_attempt_at` et `rejection_reason` décrivent
l'attente. La CLI affiche `PAUSED`. Le Portal affiche les captures en attente et
les erreurs, sans commande explicite de reprise ni libellé de pause. Ce statut
agrégé ne donne pas l'identifiant exact de la capture. Retrouvez son ID complet
dans la liste des sauvegardes du space, qui contient aussi des sauvegardes
ordinaires. Un ID qui ne correspond pas à une capture est refusé ; une capture
valide qui n'est pas en pause reste inchangée.

```bash
uv run python scripts/mcp_cli.py graph status my-proj
uv run python scripts/mcp_cli.py backup list --space-id my-proj
uv run python scripts/mcp_cli.py bank archive-retry my-proj PREIMAGE_ID
```

Remplacez `PREIMAGE_ID` par l'ID complet, avec son préfixe de space. La reprise
requiert `manage` et revérifie l'identité du space, la destination, la route
DirectLocal et les empreintes des sources. Elle remet le travail à disposition
du worker existant, sans nouvelle compaction ni ingestion immédiate.
`MID_AUTO_ARCHIVE=false` empêche toujours son exécution. Corrigez la cause avant
de reprendre : un profil, un budget d'entrée ou un checkpoint incompatible
restent refusés. Cette commande ne contourne aucune de ces gardes.
Conservez la bank, la préimage, le travail en attente et le checkpoint avant
une récupération opérateur distincte. Un ancien binaire peut refuser les
nouveaux codes et rétablir l'ancienne politique de timeout : revenir en arrière
ne suffit pas à réparer l'archive.

Les résultats LONG historiques portent `preimage_id`, `bank_path`,
`captured_at`, le SHA source et `ingested_at`. La date de capture ou d'indexation
ne prouve ni la date de validité d'un fait, ni son actualité. Pour répondre sur
l'état courant, un consommateur doit relire le fichier MID actuel et les notes
SHORT récentes en complément des sources historiques datées. LONG ne résout
pas automatiquement les contradictions temporelles. Voir le
[contrat des outils d'archive](docs/MCP_TOOLS_SPEC.md).

Le compacteur résume la mémoire de moyen terme pour qu'une nouvelle conversation
retrouve l'état utile, les décisions et le travail ouvert. Le programme prépare
les passages récents et non datés ; le modèle extrait les enseignements de
l'historique ancien, puis rédige le résumé en anglais. Les dates guident la
lecture, sans prouver à elles seules qu'une affirmation est encore vraie.

Le résultat doit être non vide et strictement plus petit ; aucun pourcentage
minimal de rétention ni taille finale obligatoire ne s'applique. Le programme
préserve les titres H1 et les chemins. Une seule génération corrective par
fichier est partagée entre toutes les étapes ; les timeouts et autres erreurs
du fournisseur restent terminaux. Les corps générés sont vérifiés avec la
grammaire Markdown de l'éditeur de consolidation.

`bank_compact --apply` ne peut écrire que sur une route DirectLocal. Tous les
résultats sont préparés avant la sauvegarde vérifiée, les écritures et leur
relecture ; le rollback existant reste borné. Une route Project Mesh partagée
est refusée avant l'inférence ou l'écriture. Une requête incompatible avec le
contexte est refusée avant son envoi. La compaction ne fournit pas de stockage
multipart ni de reprise durable après crash. En 1.6.0, les captures vérifiées
avant compaction sont conservées et projetées de manière asynchrone dans LONG
avec une ontologie automatique.

La séparation entre récent et historique conserve ensemble les passages d'une
même date à la frontière, même au-delà du repère de volume ; la garde de contexte
reste applicable.

La mise à niveau depuis 1.5.0 ne demande ni nouvelle variable d'environnement
ni migration de stockage. Un résumé peut désormais représenter moins de 5 %
de son original : vérifier une copie représentative avant application sur une
bank importante. Le contrat détaillé est dans la
[spécification MCP](docs/MCP_TOOLS_SPEC.md).

### `long` — ontologie / graphe de connaissances (historiquement `graph_*`)

| Outil              | Paramètres                                           | Description                                                                                                  |
| ------------------ | ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| `graph_connect`    | `space_id`, `url`, `token`, `memory_id`, `ontology?` | Attache le moteur du tier `long` à un space. Teste la connexion, crée la mémoire de connaissances si besoin. Alias cible `long_connect`. |
| `graph_push`       | `space_id`, `include_volatile?`                      | Ingère le contenu canonique `mid` dans le graphe `long`. Delete + re-ingest, nettoyage orphelins. **Pas un canal bidirectionnel de routine** — voir plus bas. |
| `graph_status`     | `space_id`, `include_graph?`, `archive?`             | Statut et stats du graphe ; `archive=true` lit le Memory Vault existant sans le créer (défaut : mémoire documentaire) ; détail du graphe optionnel. Alias `long_status`. |
| `graph_disconnect` | `space_id`, `use_embedded?`                          | Détache le moteur `long`, ou revient au runtime embarqué avec `use_embedded=true` (**manage**) ; les données restent intactes. Alias `long_disconnect`. |
| `long_ingest`      | `space_id`, `documents`, `mode?`, `include_volatile?` | Planifie l'ingestion de documents canoniques ; `apply` reste différé en V1. Outil direct, sans jumeau `graph_*`. |
| `long_query`       | `space_id`, `query`, `limit?`                        | Requête sémantique read-only sur le moteur long dérivé. Outil direct, sans jumeau `graph_*`.                |
| `long_reindex`     | `space_id`                                             | Opération **manage** cachée et non idempotente : reconstruit explicitement une projection embarquée `reindex_required` pendant une fenêtre de maintenance. |

`long_reindex` reste appelable par son nom exact mais n'apparaît pas dans la
découverte normale. Il refuse les bindings `graph_connect` externes et ne doit
jamais être relancé automatiquement après un timeout ambigu. Une erreur avec
`phase="activated"` signifie que l'activation ne peut plus être exclue ; voir le
[runbook de déploiement](docs/DEPLOYMENT.md#bounded-embedding-reindex).

Pour les documents, le parcours pris en charge en 1.6.0 utilise une ontologie
choisie (nom ou YAML) avec `long_ingest_async`. Le CLI `hivemind-ingest` fournit
le découpage par lots, le suivi et la resoumission des sources inchangées ; voir
son [guide d'utilisation](tools/hivemind-ingest/README.md).

L'ontologie automatique pour l'ingestion documentaire est prévue en **1.7.0**.
Son implémentation est déjà présente pour la qualification expérimentale, mais
ne fait pas partie du support documentaire 1.6.0. Ce calendrier est distinct
des captures historiques MID, qui utilisent une ontologie automatique en 1.6.0.

Le client Go autonome 1.7.0 est préparé séparément du serveur. Sa distribution
publique est limitée aux binaires Linux/macOS AMD64/ARM64 ; ces nouveaux
binaires ne sont pas encore publiés. La copie du client conservée ici est figée
pour les qualifications historiques du serveur ; le guide ci-dessus documente
ce parcours 1.6. Cette copie n'est pas la source de maintenance du nouveau client.
Le [contrat d'ingestion](docs/MCP_TOOLS_SPEC.md) décrit le parcours expérimental
`options={"ontology": "auto"}`, les formats, les limites de reprise et les
diagnostics. `Other` et `RELATED_TO` mesurent les résidus, pas la justesse
sémantique.

### Backup

| Outil             | Paramètres                       | Description                                       |
| ----------------- | -------------------------------- | ------------------------------------------------- |
| `backup_create`   | `space_id`, `description?`       | Crée un snapshot complet sur S3                   |
| `backup_list`     | `space_id?`                      | Liste les backups disponibles                     |
| `backup_restore`  | `backup_id`, `confirm?=False`, `unsafe_recovery?=False` | **manage** ; `confirm=True` est toujours requis. Normalement le space ne doit pas exister. Sur un space partagé/non sûr, ajouter `unsafe_recovery=True` pour la recovery explicite en avant ; la corruption reste refusée fail-closed. |
| `backup_download` | `backup_id`                      | Télécharge en tar.gz base64                       |
| `backup_delete`   | `backup_id`, `confirm?=False`    | **manage** ; supprime un backup ordinaire avec `confirm=True`. Les préimages de compaction sont conservées (`compaction_preimage_protected`). |

La compaction DirectLocal conserve ses préimages vérifiées et inscrit
leur projection historique dans une file durable. Un worker reprend cette
projection vers LONG après interruption, sans faire dépendre MID du graphe.
Pour les nouvelles captures, l'ontologie est calculée automatiquement sur la
première capture complète, puis réutilisée sans recalcul pour les suivantes.
Les documents gardent leur propre choix d'ontologie ; une recherche dans le
même space retrouve documents et archives. Aucun service ou réglage supplémentaire
n'est nécessaire. La liaison locale durable d'archives de chaque destination
reste séparée de la configuration de connexion. Une reconnexion au même parent
conserve la capture initiale et le catalogue ; les archives sont lisibles
immédiatement, sans attendre le worker. Les anciennes captures en attente conservent leur destination
initiale : aucun graphe existant n'est migré ou reclassé implicitement.
`long_status.mid_archive_projection` expose les captures en attente, leur
ancienneté et un éventuel code d'erreur. Si le premier catalogue est bloqué, les
captures suivantes attendent aussi, avec leurs sources brutes conservées :
consulter cet état et corriger les problèmes réparables de source ou de route.
En cas de perte ou de corruption extérieure de l'état local, une archive orpheline
dont le catalogue n'est pas gelé nécessite la restauration de sa liaison et de son
checkpoint d'origine depuis un backup vérifié, ou une investigation opérateur ;
les tentatives répétées ne réparent pas cet état.
Le worker ne saute jamais une capture invalide pour démarrer depuis une autre.
Si les archives sont indisponibles, les résultats documentaires de recherche,
requête et liste restent disponibles avec `partial: true` et des avertissements
de portée `mid_archive` ; ils ne représentent pas l'ensemble des archives.
Les sources brutes restent conservées :
chaque tentative de compaction laisse un snapshot complet, sans purge automatique
ni suppression par l'outil produit. Le volume stocké et le coût de la liste des
backups augmentent avec le nombre de snapshots ; la gestion directe du stockage
reste une intervention opérateur distincte.
L'évolution continue de l'ontologie et la compaction Mesh restent distinctes ;
ce raccordement ne constitue pas une qualification des gros volumes ou du parsing.

### Admin

| Outil                | Paramètres                                                        | Description                                                                                                    |
| -------------------- | ----------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| `admin_audit_recent` | `limit?=50`                                                       | Admin uniquement, événements console/auth newest-first du buffer en mémoire par instance (`1..500`) ; métadonnées et clés d'arguments seulement, jamais les valeurs ni les IDs de space |
| `admin_create_token` | `name`, `permissions`, `space_ids?`, `expires_in_days?`, `email?` | Création globale admin/bootstrap ; scopes initiaux seulement pour une cible non-admin, cible admin persistée avec `[]` ; secret + hash complet affichés une fois |
| `admin_list_tokens`  | —                                                                 | Liste les tokens actifs                                                                                        |
| `admin_revoke_token` | `token_hash`                                                      | Révoque un token (le rend inutilisable)                                                                        |
| `admin_delete_token` | `token_hash`                                                      | Supprime physiquement un token du registre (irréversible)                                                  |
| `admin_purge_tokens` | `revoked_only?`, `confirm?=False`                                 | Purge en masse : révoqués seuls par défaut ; tous les tokens exigent une confirmation explicite               |
| `admin_update_token` | `token_hash`, `permissions?`, `email?`, `space_ids?` ou `space_ids_add?` / `space_ids_remove?` | Mise à jour unitaire ; remplacement et delta des scopes sont exclusifs ; promotion efface les scopes et downgrade repart vide |
| `admin_bulk_update_tokens` | `names?`, `name_contains?`, `has_space?`, `permissions?`, `email?`, `space_ids_add?`, `space_ids_remove?`, `include_revoked?` | Mise à jour de masse filtrée ; scopes en delta add/remove uniquement                                          |
| `admin_gc_notes`     | `space_id?`, `max_age_days?`, `confirm?`, `delete_only?`, `expected_eligible_set_token?` | Garbage Collector : dry-run, consolidation ou suppression conditionnelle des notes orphelines                  |

Les écritures GC sont routées en fail-closed : chaque space candidat doit se
résoudre en `DIRECT_LOCAL` avant toute notice, consolidation ou suppression.
La suppression est explicitement en deux étapes : lancez d'abord un dry-run et
conservez son `eligible_set_token` opaque, puis renvoyez cette valeur comme
`expected_eligible_set_token` avec `confirm=true, delete_only=true`. Toute
dérive de l'ensemble exact des clés est refusée sans suppression ; une opération
partielle retourne les comptes réels traités/supprimés/échoués au lieu d'annoncer
un succès complet.

### Alias de compatibilité

Les alias canoniques de tier `short_*` / `mid_*` / `long_*` (jeu exact suivi
par [`tests/fixtures/tool_surface.json`](tests/fixtures/tool_surface.json) et
documenté par outil dans
[`docs/TOOL_MAPPING.md`](docs/TOOL_MAPPING.md)) sont
**enregistrés et appelables** — un mince
ré-enregistrement de la fonction *identique*, jamais une copie divergente.
Les noms historiques `live_*` / `bank_*` / `graph_*` sont des **alias de
compatibilité supportés indéfiniment** : aucune date de retrait, aucun
timer. Les appelants utilisant les noms historiques continuent de
fonctionner sans changement.

Les nouvelles intégrations devraient préférer `short_*` / `mid_*` /
`long_*` — c'est la grammaire recommandée pour l'avenir. Tout retrait
futur est **gated par ADR** (ADR-0005) : une dépréciation Stage B d'au
moins une release publique doit précéder tout retrait Stage C, et aucun
retrait n'est jamais déclenché automatiquement par date ou numéro de
release. Pour la politique complète, voir
[`docs/MCP_TOOLS_SPEC.md#compatibility--deprecation-expectations`](docs/MCP_TOOLS_SPEC.md#compatibility--deprecation-expectations).

- Politique (ADR-0005) : [`docs/MCP_TOOLS_SPEC.md#compatibility--deprecation-expectations`](docs/MCP_TOOLS_SPEC.md#compatibility--deprecation-expectations)
- Mapping par outil : [`docs/TOOL_MAPPING.md`](docs/TOOL_MAPPING.md)
- Grammaire et sémantique des tiers (ADR-0002) : [`docs/TOOL_MAPPING.md#invariants`](docs/TOOL_MAPPING.md#invariants)

---

## 🌐 Tier long — ontologie / graphe de connaissances

Le tier `long` est un **moteur d'ontologie / graphe de connaissances**
lié au space en interne. Il extrait des entités et relations typées du
contenu canonique et les stocke dans un graphe de connaissances
navigable pour du **rappel associatif** — le moment « comprendre ».

> ### Frontière d'autorité (non négociable)
>
> Le tier `long` est une **projection sémantique dérivée uniquement**.
> Il n'est **jamais** la source de validité de commit, de rollback,
> d'audit, de tombstones, de watermarks ou de recovery, et se situe
> **en dehors du chemin de commit**. `mid` (la bank consolidée) et les
> fichiers canoniques du dépôt restent l'autorité ; le graphe `long`
> localise et associe, il ne confirme pas.
>
> Cette frontière est dérivée du protocole. Voir le
> [mapping public des tiers et de l'autorité](docs/TOOL_MAPPING.md#invariants)
> (ADR-0002 / ADR-0004).

### `graph_push` est une ingestion, pas un canal de routine

`graph_push` est une **ingestion unidirectionnelle** du contenu
canonique `mid` dans le graphe `long` — pas une synchronisation
bidirectionnelle de routine. Pousser toute la bank à chaque cycle
enseigne au graphe du contenu transitoire qu'une compaction ultérieure
laissera bloqué en état obsolète. Les flux de routine doivent ingérer
des **documents stables et canoniques** avec des clés `source_path`
stables ; les fichiers de focus volatiles (ex. `activeContext.md`,
`progress.md`) ne sont pas poussés directement comme connaissances stables.
Leurs captures historiques immuables suivent le parcours automatique d'archives
MID décrit plus haut, avec leur provenance et leur propre ontologie.
`graph_push` reste disponible pour un bootstrap one-shot et des
opérations de debug / migration explicites.

### Workflow

```
1. bank_consolidate(space_id)
   └─ Construit la bank mid canonique (appeler une seule fois ; ne pas poller sauf demande)

2. graph_push(space_id)
   ├─ La première push lie automatiquement le space au runtime long embarqué
   │  (memory_id dérivé du space_id, ontologie "general" — sans graph_connect)
   ├─ Pour chaque fichier canonique modifié : delete + re-ingest (recalcul du graphe)
   ├─ Nettoie les documents supprimés (entités orphelines retirées)
   └─ Met à jour les métriques d'ingestion (last_push, push_count)

3. graph_status(space_id)
   └─ Stats : entités, relations, top entités, documents...
```

Override avancé / diagnostic uniquement : `graph_connect(space_id, url,
token, memory_id, ontology?)` (canonique : `long_connect`) re-pointe un
space vers un moteur externe ou choisit une ontologie non par défaut —
jamais une étape requise du workflow de routine.

Chaque push est un **refresh complet** du graphe pour ce fichier : les
fichiers existants sont supprimés puis ré-ingérés pour que le moteur
recalcule les entités guidées par ontologie et les relations typées
avec le contenu à jour.

### Ontologies disponibles

| Ontologie           | Usage                                       |
| ------------------- | ------------------------------------------- |
| `general` (défaut)  | Polyvalente : FAQ, specs, certifications    |
| `legal`             | Documents juridiques, contrats              |
| `cloud`             | Infrastructure cloud, fiches produit        |
| `managed-services`  | Services managés, infogérance               |
| `presales`          | Avant-vente, RFP/RFI, propositions          |

---

## 🖥️ Interface web

Ouvrez le Portal à l’adresse `http://localhost:8080/`, puis sélectionnez un space.
Son en-tête contient deux raccourcis pour la Live View. Le mode **Superviseur**
donne accès au fil SHORT, aux filtres et aux tiroirs de détail. Le mode **TV**
présente le fil, les statistiques et les consolidations sur un écran 16:9.
Les favoris `/live?space=…` ouvrent le mode Superviseur du space.

### API REST (5 endpoints)

| Endpoint                        | Description                                              |
| ------------------------------- | -------------------------------------------------------- |
| `GET /api/spaces`               | Liste des spaces                                         |
| `GET /api/space/{id}`           | Infos complètes (meta + rules + stats + tier long)       |
| `GET /api/live/{id}`            | Notes `short` (filtres : `?agent=`, `?category=`, `?limit=`) |
| `GET /api/bank/{id}`            | Liste des fichiers bank `mid`                            |
| `GET /api/bank/{id}/{filename}` | Contenu d'un fichier bank `mid`                          |

Ces endpoints de lecture acceptent un Bearer Token. Le Portal utilise sa session authentifiée.

### Hivemind Portal (`/`)

Le Portal à routes hash est disponible sur `/` et
utilise le proxy authentifié `/api/tool` pour ses workflows opérateur :

```
http://localhost:8080/
```

| Section | Fonctionnalités |
| --- | --- |
| **Dashboard** | Spaces consolidés le plus récemment (12 au maximum selon l'écran) avec leurs totaux cumulés, puis les statistiques de leur activité ; états vides sur une ligne |
| **Operations** (Operator tools) | Liste des opérations (actives et en échec signalées) filtrée par space, période, famille, résultat et origine, avec leurs détails et le travail actif ; les administrateurs y trouvent aussi les diagnostics du service. Le périmètre est conservé dans l'URL et les drill-downs du Dashboard l'ouvrent avec le périmètre exact |
| **Spaces** | Index des spaces avec compteurs short/mid/long et labels d'état ; point d'entrée vers Space Detail (création visible seulement pour manage/admin) |
| **Space Detail** | Onglets Memory (Short / Mid), Consolidation, Long memory, Rules, Access, Backups et Maintenance selon les permissions ; lien Global audit vers l'audit de l'instance |
| **Consolidation** | Lanes/jobs de consolidation (queued / running / succeeded / failed) et le filtre de planification stale-banks |
| **Audit** | Événements console/auth récents via `admin_audit_recent` (admin uniquement, cette instance, en mémoire depuis le redémarrage) |
| **Access** | Gestion des tokens et de l'accès aux spaces : création (manager-safe vs admin), invitation par hash exact, update / révocation / suppression / purge avec confirmations typées |
| **Outils opérateur** | Backups (création / restauration / suppression) et Maintenance (compact, repair, GC, purge) derrière des confirmations explicites |

- **Auth** : chaque personne se connecte avec son propre compte, un compte Hivemind local ou le fournisseur d'identité de l'organisation ; la session est portée par un cookie HttpOnly et chacun voit ce que ses droits permettent. Les tokens d'agent servent aux clients MCP et à la CLI : ils n'ouvrent pas de session Portal.
- **Barre commune** : un heartbeat partagé de Core contrôle le stockage, Chat et Embedding toutes les 30 secondes. Le Portal lit automatiquement ce résultat en cache, indépendamment du rafraîchissement optionnel des vues, et affiche l’heure du dernier contrôle serveur. Les résultats expirés ou indisponibles ne conservent pas un état vert. Le survol ou le focus clavier de l’indicateur ouvre l’aperçu sans requête : états, latences de disponibilité, bucket quand il est fourni, modèles/fournisseurs et dimensions d’embedding selon les droits existants du backend. Les identités modèles restent absentes de la réponse anonyme. Ces temps mesurent le contrôle de disponibilité, pas une génération ou un calcul d’embedding. Il n’y a plus de contrôle manuel Check services ni de modale de santé. Le pied de navigation affiche l’instance et la version. Les anciens liens vers les tiers d’un space restent valides.
- **Rafraîchissement** : le contrôle commun Auto-refresh est désactivé par défaut et propose 15/30/60 secondes aux vues qui l'intègrent. Les autres vues gardent leur fonctionnement actuel jusqu'à leur intégration Portal. Seule cette préférence est mémorisée dans le navigateur ; la déconnexion la désactive.
- **Activité du Dashboard** : le suivi reste actif au repos lorsqu'il est activé, pour les spaces affichés. Les nouveaux spaces apparaissent après un rafraîchissement manuel. Le Dashboard ne lit plus de notes : elles se lisent dans l'onglet Memory du space ou dans la Live View du space.
- **Lecture dans Memory** : SHORT regroupe les notes en attente par jour local du navigateur. Les filtres agent, catégorie et Since… ne changent qu'après Apply filters. MID présente tous les fichiers par onglets et relit le fichier sélectionné sans perdre la position de lecture. Modification du fichier, dernière consolidation et dernier rafraîchissement ont des dates distinctes.
- **Long memory** : cinq panneaux distincts, Overview, Ontology, Documents,
  Ingestion jobs et Graph. Consultez et validez les définitions YAML disponibles
  sans changer l'ontologie configurée. Filtrez les documents et chargez leur
  contenu explicitement. Suivez les jobs d'ingestion avec Auto-refresh optionnel
  et demandez leur annulation après confirmation. Graph affiche une projection
  limitée à 160 nœuds et 320 liens, avec recherche et sélection locales.
  Chaque panneau charge ses propres données via les API existantes.
- **Compatible CSP** : zéro handler inline, tout via `data-action` + délégation d'événements
- **Connexion d'un client** : Access guide la création du token, la sauvegarde du secret, l'attribution des spaces et la configuration Codex ou Claude Code. L'URL MCP externe est saisie par l'opérateur ; le snippet utilise `HIVEMIND_TOKEN`, jamais le secret. Le rejeu reprend uniquement les accès non confirmés. Done et Finish later ferment les instructions sans certifier la connexion.
- **Le tier long est dérivé, jamais autoritaire** : jamais une source de commit,
  rollback, audit, appartenance ni recovery — le panneau long de Space Detail
  rend son état réel (ou un échec honnête), jamais un « désactivé » neutre.
- **Mono-tenant** : la liste `space_id` d'un token est une allowlist, pas une
  frontière de tenant (Hivemind OSS est mono-tenant).
- **Périmètre d'audit honnête** : la vue Audit est best-effort, non persistante
  et non exhaustive ; elle conserve uniquement les clés d'arguments (jamais
  les valeurs ni les IDs de space), et les appels d'outils MCP `/mcp` ne sont
  pas listés

---

## 🔌 Intégration MCP

> 📖 **Guides complets** : voir les guides d'intégration par client pour la
> configuration pas à pas (config serveur, custom instructions, workflow,
> multi-agents, troubleshooting) :
> [`CLAUDE_CODE_INTEGRATION.fr.md`](CLAUDE_CODE_INTEGRATION.fr.md),
> [`CODEX_INTEGRATION.fr.md`](CODEX_INTEGRATION.fr.md).

### Avec Claude Desktop

L'interface de connecteurs distants de Claude Desktop attend actuellement un
OAuth supporté et n'accepte pas le header bearer statique de Hivemind.
Anthropic ne documente pas non plus d'expansion sûre d'une variable
d'environnement pour ce header dans `claude_desktop_config.json`. En attendant
l'évolution d'un de ces contrats, utilisez Claude Code pour cet accès et ne
copiez jamais un token dans un dépôt. Voir la
[frontière Desktop précise](CLAUDE_CODE_INTEGRATION.fr.md#-avec-claude-desktop).

### Via Python (client MCP)

```python
import os

from mcp.client.streamable_http import streamable_http_client
import httpx2
from mcp import ClientSession

async def example():
    headers = {"Authorization": f"Bearer {os.environ['HIVEMIND_TOKEN']}"}
    async with httpx2.AsyncClient(headers=headers) as http_client, streamable_http_client(
        "http://localhost:8080/mcp", http_client=http_client,
    ) as (r, w):
        async with ClientSession(r, w) as session:
            await session.initialize()

            # Charger tout le contexte mid
            result = await session.call_tool("mid_read_all", {
                "space_id": "mon-projet"
            })

            # Écrire une note short
            await session.call_tool("short_note", {
                "space_id": "mon-projet",
                "category": "observation",
                "content": "Build passing en CI"
            })
```

---

## 💻 CLI et shell

### Installation de la CLI

```bash
uv sync --locked --dev
export MCP_URL=http://localhost:8080
export MCP_TOKEN=votre_token
```

### Commandes CLI (Click)

```bash
uv run python scripts/mcp_cli.py health
uv run python scripts/mcp_cli.py whoami                       # Identité du token courant
uv run python scripts/mcp_cli.py about
uv run python scripts/mcp_cli.py space list
uv run python scripts/mcp_cli.py space create mon-projet \
  --description "Mon projet" \
  --rules-file RULES/live-mem.standard.memory.bank.md
uv run python scripts/mcp_cli.py token create agent-cline -p read,write   # appelant manage/admin ; sans scope initial
uv run python scripts/mcp_cli.py space invite mon-projet sha256:<64-hex-minuscules>
uv run python scripts/mcp_cli.py live note mon-projet observation "Build OK"   # short
uv run python scripts/mcp_cli.py bank consolidate mon-projet --json            # ACK mid async ; arrêt ici
```

Pour ce parcours opérateur explicite, copiez le `job_id` retourné puis effectuez
un contrôle ultérieur choisi (jamais une boucle de polling automatique) :

```bash
uv run python scripts/mcp_cli.py bank consolidation-status <job_id> --json
```

N'exécutez la suite que lorsque ce contrôle indique l'état terminal
`"status": "succeeded"` ; `running`, `queued`, `failed`, `not_found` ou une
erreur impose l'arrêt avant toute lecture de bank ou push long.

```bash
uv run python scripts/mcp_cli.py bank read-all mon-projet                      # mid
uv run python scripts/mcp_cli.py graph push mon-projet    # long — la 1re push auto-bind au runtime embarqué
uv run python scripts/mcp_cli.py graph status mon-projet  # long — état connexion + stats graphe
uv run python scripts/mcp_cli.py graph query mon-projet "Build" --json
# Override avancé / diagnostic uniquement (moteur externe, ontologie non par défaut) :
uv run python scripts/mcp_cli.py graph connect mon-projet URL TOKEN MEM-ID -o general
uv run python scripts/mcp_cli.py graph disconnect mon-projet
# Maintenance : valide/provisionne le runtime embarqué puis remplace l'override
# sans supprimer les données du graphe distant ni ingérer de documents.
uv run python scripts/mcp_cli.py graph use-local mon-projet
```

### Shell interactif

```bash
uv run python scripts/mcp_cli.py shell
```

Autocomplétion, historique, affichage Rich. Voir
[scripts/README.md](scripts/README.md) pour la référence complète.

---

## 🧪 Tests

Script de tests unifié avec suites sélectionnables via `--suite` :

```bash
docker compose up -d --wait   # Prérequis (S3 externe configuré dans .env)

# Toutes les suites
uv run python scripts/test_recette.py --url http://localhost:8080

# Une seule suite
uv run python scripts/test_recette.py --suite recette     # Pipeline agent
uv run python scripts/test_recette.py --suite isolation    # Isolation space-scope
uv run python scripts/test_recette.py --suite qualite      # Régression des outils MCP

# Suite tier long — exerce le chemin override explicite graph_connect
# contre un moteur long fourni par l'opérateur ; sautée sans
# --graph-url / --graph-token. Le chemin nominal embarqué (auto-bind) ne
# demande aucun flag (cf. quickstart : long_push se lie tout seul).
uv run python scripts/test_recette.py --suite graph \
  --graph-url http://host.docker.internal:8080 \
  --graph-token votre_token

# Lister les suites disponibles
uv run python scripts/test_recette.py --list
```

| Suite       | Description                                                                              |
| ----------- | ---------------------------------------------------------------------------------------- |
| `recette`   | Pipeline complet : token → notes `short` → consolidation LLM → bank `mid`                |
| `isolation` | Refus provisioning writer, create/auto-grant/invite manager, isolation cross-space, filtrage backup |
| `qualite`   | Régression des outils MCP : system, admin, space, short, mid, backup, GC                 |
| `graph`     | Chemin override explicite `graph_connect` du tier `long` : connect, push, status, disconnect (sautée sans `--graph-url`/`--graph-token`) |

La suite protocole Hivemind importée tourne aussi sous `pytest`. Pendant
l'itération, exécuter uniquement les tests ciblés nécessaires au comportement
modifié et à ses risques. Réutiliser les preuves valides et diagnostiquer les
échecs avec des reproductions ciblées. L'attente d'un runner CI n'impose pas
une suite locale complète. Ne pas pousser uniquement pour obtenir un retour
de tests. Pour la documentation, vérifier le diff et les contrats concernés.

```bash
git diff --check
# Exemple : sélectionner uniquement les cas concernés par la modification.
uv run pytest tests/test_hivemind_state.py -k '<comportement_concerne>'
```

---

## 🔒 Sécurité

Le [rapport de sécurité de la 1.5.3](docs/SECURITY_AUDIT_1.5.3.md), en anglais,
documente les sept corrections applicatives conservées dans la 1.6.0, la mise à
jour de dépendance ainsi que le périmètre et les limites de cet audit. Le suivi
global reste ouvert ; il ne s'agit pas d'une certification de sécurité.

### Authentification

- **Bearer Token** obligatoire sur toutes les requêtes MCP
- **Clé bootstrap** pour créer le premier token admin
- **Tokens SHA-256** stockés sur S3 (jamais en clair)
- **Hiérarchie de permissions à 4 niveaux** : admin ⊃ manage ⊃ write ⊃ read
- **Portée par space** : l'allowlist `space_ids` par token est la **seule**
  primitive d'isolation (mono-tenant — voir
  [Ce que Hivemind ne revendique PAS (V1)](#-ce-que-hivemind-ne-revendique-pas-v1))
- **Frontière writer** : `write` ne mute que les spaces allowlistés ; aucune
  création de space/token ni extension d'accès
- **Frontière manager** : `manage` peut créer de nouveaux spaces arbitraires et
  déléguer des managers non-admin transitivement ; les invitations à un space
  existant restent bornées par l'allowlist de l'appelant (ADR-0022)

### WAF (Caddy + Coraza)

- **OWASP CRS** : injection SQL/XSS, path traversal, SSRF
- **Rate Limiting** : 600 événements HTTP MCP/min/IP (Streamable HTTP)
- **Edge Mesh** : activé par défaut, avec 120 requêtes pair/min et plafond brut 256 Kio avant
  Coraza ; l'authentification Ed25519 reste applicative
- **TLS automatique** : Let's Encrypt en production (`SITE_ADDRESS=domaine.com`)
- **Conteneur non-root** : utilisateur `mcp`

> Plusieurs acceptations de sécurité héritées supposaient un opérateur unique
> de confiance. Elles sont re-formulées comme responsabilités explicites du
> déployeur dans le contrat public de modèle de menace,
> [`docs/SECURITY.md`](docs/SECURITY.md), dans le périmètre OSS
> [mono-tenant](docs/EXTENSION_POINTS.md) (ADR-0003).

---

## 📂 Structure du projet

```
hivemind/
├── src/live_mem/              # Code source (outils MCP + interface web)
│   ├── server.py              # Serveur MCPServer (SDK 2) + middlewares
│   ├── config.py              # Configuration pydantic-settings
│   ├── auth/                  # Authentification (check_access = isolation allowlist)
│   ├── static/                # Portal et Live View intégrée
│   ├── core/                  # Services métier
│   │   ├── storage.py         #   Stockage S3 durable
│   │   ├── space.py           #   CRUD des spaces mémoire
│   │   ├── live.py            #   Notes short (append-only)
│   │   ├── consolidator.py    #   Pipeline LLM de consolidation mid
│   │   ├── graph_bridge.py    #   Ingestion tier long (projection dérivée)
│   │   ├── tokens.py          #   Gestion des tokens SHA-256
│   │   ├── backup.py          #   Snapshots S3
│   │   └── ...
│   └── tools/                 # Outils MCP (8 modules)
│       ├── system.py          #   system_* (transverse)
│       ├── space.py           #   space_*  (transverse)
│       ├── access.py          #   token_create + space_invite_token (manage)
│       ├── live.py            #   live_*  → short_*
│       ├── bank.py            #   bank_*  → mid_*
│       ├── graph.py           #   graph_* → long_*
│       ├── backup.py          #   backup_* (transverse)
│       └── admin.py           #   admin_*  (transverse)
├── scripts/                   # CLI + Shell + Tests
├── waf/                       # Caddy + Coraza WAF
├── docs/                      # Déploiement, sécurité, migration, docs protocole/outils
├── assets/brand/              # Assets de marque (licence + provenance des hashs)
├── docker-compose.yml
├── Dockerfile
├── pyproject.toml
└── uv.lock
```

> Le package source et plusieurs noms de modules portent
> encore l'identité importée `live_mem` / `graph_bridge`. La grammaire
> publique est une couche additive ; les renommages de source sont des
> travaux ultérieurs, pas des changements de comportement.

---

## 🔍 Troubleshooting

### Le service ne démarre pas

```bash
docker compose logs hivemind --tail 50
docker compose logs waf --tail 20
```

### 401 Unauthorized

- Vérifiez votre token : `Authorization: Bearer VOTRE_TOKEN`
- La clé bootstrap n'est pas un token — créez d'abord un token via
  `admin_create_token`

### La consolidation échoue

- Vérifiez les credentials LLM dans `.env`
- Le timeout par défaut est de 1800 s (30 min) par appel LLM — augmentez
  `CONSOLIDATION_TIMEOUT` si besoin
- `bank_consolidate` retourne un accusé de job async (`running` ou
  `queued`) avec `next_action="return_to_user_without_polling"` ;
  appelez-le une seule fois et ne surveillez/pollez pas sauf demande
  explicite
- `bank_consolidation_status(job_id)` reste disponible pour des checks
  de statut manuels uniquement

---

## 🤝 Contribuer

Le développement se passe **via GitHub** — issues, pull requests et revues
de code. Les contrats d'architecture publics vivent dans
[`docs/ARCHITECTURE_CONTRACTS.md`](docs/ARCHITECTURE_CONTRACTS.md),
[`docs/MCP_TOOLS_SPEC.md`](docs/MCP_TOOLS_SPEC.md) et
[`docs/PROJECT_MESH.md`](docs/PROJECT_MESH.md). Lisez
[`CONTRIBUTING.md`](CONTRIBUTING.md) avant d'ouvrir une issue ou une pull request.

---

## 🗺️ Carte de la documentation

L'anglais constitue le contrat canonique ; les guides français préservent les
comportements critiques sans imposer une parité ligne à ligne.

| Besoin | Point de départ |
| --- | --- |
| Lire la documentation du produit | [docs.hivemind.lesur.ai](https://docs.hivemind.lesur.ai/) (en anglais) ; le [guide utilisateur](https://docs.hivemind.lesur.ai/fr/use/) y est aussi en français |
| Évaluer ou installer Hivemind | Ce README, puis [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) |
| Connecter un agent | [`docs/AGENT_MEMORY_SETUP.md`](docs/AGENT_MEMORY_SETUP.md), puis le guide [Codex](CODEX_INTEGRATION.fr.md) ou [Claude Code](CLAUDE_CODE_INTEGRATION.fr.md) |
| Comprendre les outils et permissions | [`docs/MCP_TOOLS_SPEC.md`](docs/MCP_TOOLS_SPEC.md), [`docs/TOOL_EXPOSURE.md`](docs/TOOL_EXPOSURE.md) et [`scripts/README.fr.md`](scripts/README.fr.md) |
| Comprendre l'architecture et ses frontières | [`docs/ARCHITECTURE_CONTRACTS.md`](docs/ARCHITECTURE_CONTRACTS.md), [`docs/POSITIONING.md`](docs/POSITIONING.md) et [`docs/PROJECT_MESH.md`](docs/PROJECT_MESH.md) |
| Sécuriser, sauvegarder, restaurer ou migrer | [`docs/SECURITY.md`](docs/SECURITY.md), [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) et [`docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.fr.md`](docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.fr.md) |
| Dépanner ou demander de l'aide | [`FAQ.fr.md`](FAQ.fr.md), [`SUPPORT.md`](SUPPORT.md) et [`SECURITY.md`](SECURITY.md) pour signaler une vulnérabilité confidentiellement |
| Contribuer | [`CONTRIBUTING.md`](CONTRIBUTING.md), [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) et [`CHANGELOG.md`](CHANGELOG.md) |

---

## 📄 Licence

Apache License 2.0

---

## 👤 Origine

Hivemind et ses moteurs mémoire d'origine ont été créés par
**Christophe Lesur**. Les releases publiques doivent conserver cette
paternité du code. Le projet est publié sous licence Apache-2.0 ; les composants
tiers conservent leurs attributions et licences propres dans
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

> L'identité de release publique est enregistrée dans [`VERSION`](VERSION) et
> le [`CHANGELOG.md`](CHANGELOG.md) public : le projet est publié sous le nom
> `hivemind` sur
> [github.com/Lesur-ai/hivemind](https://github.com/Lesur-ai/hivemind),
> versionné par le fichier `VERSION` du dépôt (SemVer).

---

*Hivemind — la couche mémoire ouverte pour la conscience collective des agents. `short · mid · long`.*
