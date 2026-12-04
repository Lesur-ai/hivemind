# RULES — Modèles Mid-Memory Hivemind

Ce répertoire contient des modèles pour créer un space Hivemind avec
`space_create`. Les rules définissent la structure Markdown mid-memory souhaitée
et guident l'organisation des notes short par le LLM consolidateur. Le même
`space_id` porte aussi le tier long dérivé et non autoritaire.

## Autorité et sécurité

La bank mid-memory est un contexte de travail partagé, pas l'unique source de
vérité. Les fichiers du dépôt, documents signés, sources originales, systèmes
métier approuvés et autres systèmes de référence restent autoritaires. La
consolidation est une transformation par LLM : elle peut omettre, résumer,
classer ou comprendre incorrectement un contenu. Toute information importante
doit être vérifiée dans sa source canonique avant d'agir.

Les rules sont insérées dans la requête envoyée au LLM configuré pendant
`mid_consolidate`. Traitez-les comme des instructions de prompt exécutables :
n'y placez ni secret, ni identifiant, ni donnée personnelle ou réglementée sans
validation préalable de toute la chaîne de stockage et de traitement LLM.

## Les rules sont-elles modifiables ?

Les rules restent normalement stables après la création afin que les
consolidations suivent une structure cohérente. Elles ne sont pas techniquement
immuables : un appelant ayant accès au space et la permission `manage` peut les
remplacer avec `space_update_rules` (CLI : `space update-rules`). Traitez cette
opération comme une migration opérateur : relisez le modèle, conservez un backup
et validez la consolidation suivante avant de vous fier à la bank mise à jour.

## Modèles disponibles

| Fichier | Domaine | Objectif |
| --- | --- | --- |
| `live-mem.standard.memory.bank.md` | Général | Workspace logiciel/projet en six fichiers : `projectbrief.md`, `productContext.md`, `activeContext.md`, `systemPatterns.md`, `techContext.md` et `progress.md`. |
| `personal.memory.bank.md` | Personnel | Mémoire du propriétaire en sept fichiers, entre activités et outils ; imports datés à la source, provenance, autorité et confirmation. Défaut des nouveaux spaces personnels via `PERSONAL_RULES_FILE`, indépendant de `DEFAULT_RULES_FILE`. |
| `book.memory.bank.md` | Écriture | Planification éditoriale avec sources, architecture narrative, contexte actif et progression. |
| `medical.memory.bank.md` | Démonstration non clinique | Organisation de notes de santé synthétiques ou correctement désidentifiées pour évaluer le classement et la vérification humaine. Ce modèle n'est ni un dossier clinique ni une aide à la décision et ne doit pas servir aux soins. |
| `presales.memory.bank.md` | Avant-vente | Analyse de proposition, personas, contradictions, arguments réutilisables et suivi d'avancement. |
| `product.management.memory.bank.md` | Product management | Vision, portfolio, recherche, design, contexte technique, discovery, communication parties prenantes, features et décisions roadmap. |
| `customer.support.memory.bank.md` | Support client et relation utilisateurs | Un seul space pour tous les comptes : prospects, early adopters, utilisateurs communautaires et clients sous contrat de support. Dix fichiers partagés plus un `account-[slug].md` par compte avec ses personnes, canaux, déploiement, fils ouverts et engagements. Couvre la gestion des parties prenantes, la pile de communication et les règles de conduite des agents présents dans les canaux partagés. Plus large qu'un modèle de consolidation. Le droit d'accès au space ne sépare pas les comptes : la séparation repose sur la disposition de la bank et sur les règles des agents, et un accord qui exige un stockage cloisonné demande un space séparé. |
| `inclusio.memory.bank.md` | Scolarisation des élèves à besoins éducatifs particuliers | INCLUSIO : coordination de la scolarisation d'élèves à besoins éducatifs particuliers sur plusieurs établissements. Socle indépendant de la juridiction et annexe d'instanciation française. Plus large qu'un modèle de consolidation : seules les sections 6, 16, 17 et 18 s'adressent au consolidateur, le reste encadre l'agent et le praticien. Exige un stockage et un traitement LLM approuvés avant toute donnée identifiante, un opérateur disposant de `manage` pour appliquer l'écriture des registres (les agents ne peuvent pas appeler `mid_write`), et une purge prouvée sur chaque emplacement ; sur Hivemind 1.6, pas de compaction ni de push LONG sur un space contenant des données identifiantes. **Operational use is blocked on the current Hivemind direct-bank-write path: synthetic qualification only until shared durable pending handoffs, atomic consolidation admission and concurrent-write protection are proved (§1.1).** |

## Créer un space

Utilisez le chemin exact du modèle et l'option nommée de description :

```bash
uv run python scripts/mcp_cli.py space create mon-projet \
  --description "Mon projet" \
  --rules-file RULES/live-mem.standard.memory.bank.md
```

L'appel MCP équivalent passe le contenu du fichier dans `rules` :

```python
space_create(
    space_id="mon-projet",
    description="Mon projet",
    rules=rules_markdown,
)
```

## Mettre à jour les rules existantes

`space_update_rules` exige l'accès au space et la permission `manage` :

```bash
uv run python scripts/mcp_cli.py space update-rules mon-projet \
  --rules-file RULES/live-mem.standard.memory.bank.md
```

Cette opération remplace `_rules.md` ; elle ne réécrit ni ne valide
automatiquement les fichiers mid-memory existants. Relisez la bank après la
consolidation.

Les spaces personnels existants gardent leurs rules et fichiers. Leur propriétaire
peut remplacer les rules via le profil personnel existant de `space_update_rules` ;
ce remplacement ne crée ni ne migre les fichiers. Un `PERSONAL_RULES_FILE`
personnalisé démarre avec une bank vide, sauf si ses octets correspondent au
modèle personnel livré.

## Créer un modèle

Définissez :

- les fichiers souhaités, leur rôle, leur taille et leur cycle de vie ;
- le mapping des catégories de notes vers ces fichiers ;
- les sources externes autoritaires et le traitement des contradictions ;
- ce que le consolidateur peut résumer, remplacer ou supprimer ;
- les exigences de vérification humaine et de traitement des données du domaine.

Un bon modèle donne une structure précise sans promettre une mémoire parfaite
ni remplacer les preuves canoniques du projet.
