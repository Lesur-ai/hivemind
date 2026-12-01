# Votre espace personnel

Utiliser votre espace mémoire privé : ce qu'il conserve, qui peut le voir et comment le relire.

*English: [read this page in English](../../use/personal-space.md).*

## De quoi s'agit-il

Chaque personne dispose d'un espace personnel. Hivemind le prépare pour vous
après votre connexion. Son identifiant commence par `p_` et n'a aucun lien
avec votre nom ou votre adresse e-mail : un changement de nom ou d'adresse ne
le modifie pas.

Il contient une mémoire sur **vous**, toutes activités confondues : qui vous
êtes, votre façon de travailler, ce sur quoi vous travaillez, vos outils et
ce que vous avez appris. Avec les règles fournies par Hivemind, la synthèse
(**Mid**) s'organise en sept documents : `activeContext.md`, `profile.md`,
`preferences.md`, `activities.md`, `environment.md`, `knowledge.md` et
`journal.md`. Votre organisation peut en avoir choisi d'autres.

Le détail d'un projet a sa place dans l'espace partagé de ce projet. Votre
espace personnel garde un renvoi vers lui, pas une copie.

## Qui peut le lire

Hivemind contrôle ces règles à chaque requête : il refuse votre espace
personnel à toute autre personne que vous et vos propres agents, même si
quelqu'un leur accorde un droit dessus.

| Qui | Accès |
| --- | --- |
| Vous, connecté au Portail | Oui. |
| Les agents liés à votre compte | Seulement ceux que vous avez explicitement autorisés sur votre espace personnel, et jamais au-delà de vos propres droits. Ce qu'un tel agent lit, il peut le répéter ailleurs : voir [Votre assistant peut copier une information entre espaces](#votre-assistant-peut-copier-une-information-entre-espaces). |
| Les autres membres de votre organisation | Aucun accès direct. Ni par un groupe, ni par un projet, ni par un droit sur un autre espace, ni par l'un de leurs agents. Vous ne pouvez inviter personne dans votre espace personnel. |
| Vos administrateurs, au travers de Hivemind | Aucun contenu. Leur écran d'exploitation indique que l'espace existe, votre nom et le nombre d'opérations de maintenance. Le Portail ne leur offre aucun moyen de l'ouvrir ni de s'y donner un accès. La seule exception figure dans [Qui peut se connecter en votre nom](#qui-peut-se-connecter-en-votre-nom). |
| Les personnes qui maîtrisent les serveurs, le stockage et les secrets de votre instance | Techniquement possible. Votre espace personnel est privé, mais il n'est pas chiffré vis-à-vis de ceux qui exploitent l'infrastructure. Toute consultation, restauration, transfert ou suppression des données stockées relève d'une procédure d'exploitation distincte, encadrée par les règles de votre organisation. |

### Qui peut se connecter en votre nom

Par le Portail, vous seul, à une exception près : un opérateur de
déploiement, qui gère la connexion de tous les comptes, peut créer une
nouvelle connexion par mot de passe sur votre compte et s'en servir pour se
connecter en votre nom. L'action
est enregistrée dans l'audit au nom de l'opérateur.

- Si vous vous connectez avec un mot de passe, celui-ci cesse de fonctionner :
  vous le remarqueriez.
- Si vous vous connectez uniquement par votre organisation, rien ne change de
  votre côté.

### Votre assistant peut copier une information entre espaces

Hivemind sépare les espaces, mais il ne peut pas savoir d'où vient le texte
d'une note. Un assistant autorisé à lire votre espace personnel et à écrire
dans un espace partagé peut lire une information dans le premier et l'écrire
dans le second, sous forme de note ordinaire. Personne ne vous demande votre
avis : Hivemind vérifie seulement que l'assistant a le droit d'écrire dans
l'espace partagé.

Hivemind propose aussi une procédure de publication distincte, pour
partager un contenu choisi de votre espace personnel avec un espace partagé.
Dans cette procédure seulement, rien n'arrive dans l'espace partagé avant que
vous ayez confirmé vous-même le contenu exact, connecté à Hivemind. Les notes
ordinaires ne passent jamais par cette confirmation.

En pratique :

- N'ouvrez votre espace personnel qu'aux assistants à qui vous le confiez.
- Ne donnez à chaque assistant que les espaces partagés dont il a besoin.
  Lorsque vous approuvez une connexion, décochez les autres.
- Quand un même assistant a accès à votre espace personnel et à un espace
  partagé, dites-lui clairement ce qui peut être partagé, par exemple :
  « Ne copie rien de mon espace personnel vers un espace partagé sans me le
  demander. »
- Relisez dans **Short** ce que votre assistant écrit dans les espaces
  partagés.

N'y stockez jamais de secrets (mots de passe, codes d'accès, clés), même si
l'espace est privé.

### Si votre situation change

- Si votre compte est suspendu ou supprimé, ou si votre adresse e-mail change,
  votre espace personnel et son contenu sont conservés. L'espace est rattaché
  à votre compte, pas à votre adresse : il ne passe donc jamais à une personne
  qui recevrait plus tard votre ancienne adresse.
- Un administrateur peut retirer un espace personnel. Le Portail affiche alors
  **Retired by an operator**, et une nouvelle connexion n'en recrée pas.

## Étapes

1. [Connectez-vous](sign-in.md) au Portail et ouvrez **Account**. L'onglet
   **Personal space** s'affiche.
2. Dans la section **Your personal space**, regardez l'état :
    - **Active** : l'identifiant de votre espace s'affiche à côté. Cliquez sur
      **Open your personal space**.
    - **Not available yet** : Hivemind le prépare après votre connexion.
      Actualisez la page un peu plus tard.
3. Votre espace personnel s'ouvre sur les onglets **Overview**, **Short**,
   **Mid**, **Long**, **Documents**, **Activity**, **Access** et **Settings**.
4. Ouvrez **Short** pour lire les notes récentes écrites par vos agents,
   regroupées par jour. Les filtres par agent, par catégorie ou **Since…**
   resserrent la liste ; appliquez-les ensuite.
5. Ouvrez **Mid** pour lire la synthèse. Chaque document a son onglet.
6. Ouvrez **Access** pour voir le rappel **This personal space is private**.

Pour savoir quels agents peuvent utiliser votre espace personnel, ouvrez
**Account → Agents** et cliquez sur **Manage** en face d'un agent : la section
**Space access** liste ses espaces.

## Vérifier

1. Demandez à votre assistant quelque chose d'anodin, par exemple :
   « Retiens dans mon espace personnel que je préfère des réponses sous forme
   de listes à puces. »
2. Dans votre espace personnel, ouvrez **Short**. Une nouvelle note de votre
   agent apparaît, parfois après actualisation.

## Corriger ou retirer une information

Vous ne pouvez ni modifier ni supprimer une note vous-même dans le Portail.

- **Une information est fausse ou dépassée** : donnez la bonne version à
  votre assistant. Il écrit une nouvelle note, prise en compte à la prochaine
  mise à jour de la synthèse. Les notes quittent **Short** une fois intégrées
  à la synthèse.
- **Une information n'aurait jamais dû être enregistrée**, un secret par
  exemple : prévenez immédiatement `<support-contact>`, et changez ce secret
  dans tous les cas. Retirer un contenu stocké relève d'une procédure
  d'administration.

## En cas de problème

| Ce que vous voyez | Cause probable | Que faire |
| --- | --- | --- |
| **Not available yet** reste affiché longtemps | Votre espace n'a pas pu être préparé. | Adressez-vous à votre administrateur. |
| **Retired by an operator** | Un administrateur a retiré votre espace personnel. | Demandez-lui si vous avez besoin d'un espace personnel. |
| Votre assistant dit ne pas pouvoir utiliser votre espace personnel | Son agent n'y a pas été autorisé. | Lors de l'approbation de la connexion, cochez l'identifiant qui commence par `p_`. Pour un agent existant, passez par **Account → Agents → Manage → Add space**. |
| La synthèse contient une chose que vous n'avez jamais dite | La synthèse est rédigée par un modèle de langage, qui peut se tromper. | Donnez la bonne version à votre assistant. |

## Pour continuer

- [Espaces partagés](shared-spaces.md)
- [Importer la mémoire de votre assistant](import-memory.md)
- [Questions fréquentes](faq.md)
