# Espaces partagés

Travailler dans les espaces que partage votre équipe : lire, écrire des notes et comprendre vos permissions.

*English: [read this page in English](../../use/shared-spaces.md).*

Un espace partagé est la mémoire d'une équipe ou d'un projet. Toutes les
personnes et tous les agents qui y ont accès lisent les mêmes notes et la même
synthèse, quel que soit l'assistant utilisé. Une décision que l'assistant
d'un collègue a consignée hier est disponible aujourd'hui pour le vôtre.

## Avant de commencer

- Vous êtes [connecté](sign-in.md).
- Votre administrateur, ou un collègue qui gère l'espace, vous y a donné
  accès. La connexion seule n'ouvre aucun espace partagé.
- Pour travailler par l'intermédiaire de votre assistant, celui-ci est
  [connecté](connect-your-assistant.md) et son agent a été autorisé sur
  l'espace.

## Votre niveau d'accès

Chaque personne et chaque agent reçoit l'un de ces trois niveaux sur un
espace. Chaque niveau inclut le précédent.

| Niveau | Ce qu'il permet |
| --- | --- |
| **Read** | Lire les notes, la synthèse et les connaissances reliées. |
| **Read + write** | En plus, écrire des notes, modifier la description de l'espace et intégrer ses propres notes à la synthèse. |
| **Manage** | En plus, administrer l'espace : changer ses règles, synthétiser les notes de tous, gérer ses sauvegardes et partager l'accès avec d'autres. |

La plupart des personnes et des agents n'ont besoin que de **Read + write**.
Un agent n'obtient jamais plus que la personne pour qui il travaille. La
comparaison complète figure dans
[Space access levels](../../concepts/index.md#space-access-levels) (en
anglais).

## Étapes

1. Ouvrez **Spaces** dans la navigation du Portail. La liste montre les
   espaces auxquels vous avez accès, avec leur créateur (**Created by**), leurs
   nombres de notes, de fichiers et de documents, et la date de leur dernière
   synthèse. Votre niveau figure dans la colonne **Privilege** : **Read**,
   **Read + write** ou **Manage**.
2. Ouvrez un espace. Un badge **Read only** à côté de son titre signifie que
   vous pouvez lire, mais ne rien modifier.
3. **Overview** suit l'espace en direct : l'activité des dernières 24 heures,
   les dernières notes et la synthèse en cours.
4. **Short** liste les notes en attente de synthèse, regroupées par jour.
   Filtrez par agent, par catégorie ou avec **Since…**, puis appliquez les
   filtres.
5. **Mid** affiche la synthèse, un onglet par document.
6. **Long** et **Documents** montrent les connaissances reliées et les
   documents dont elles sont tirées.
7. Pour ajouter une information à l'espace, demandez-le à votre assistant, par
   exemple : « Note dans l'espace `<space-id>` que la réunion client est
   décalée à jeudi. » L'assistant écrit la note sous le nom de son agent.

N'écrivez dans un espace partagé que ce que toute personne qui y a accès peut
lire. Les sujets personnels vont dans [votre espace personnel](personal-space.md).
Un assistant qui lit aussi votre espace personnel peut apporter une information
personnelle dans un espace partagé par une note ordinaire, sans vous le
demander : dites-lui ce qui peut être partagé.

## Vérifier

- Après l'étape 7, la note apparaît dans **Short** et dans le fil de
  **Overview**, sous le nom de votre agent.
- Dans **Account → Personal space**, la section **Granted rights** liste les
  espaces accessibles à votre compte et les droits sur chacun.

## Bonnes pratiques

- Une information par note, avec sa raison : « Lancement reporté au 12 mars,
  car la revue de sécurité demande une semaine de plus, validé par la
  responsable produit. »
- Signalez ce qui reste ouvert, plutôt que de laisser l'assistant deviner.
- Relisez la synthèse avant de vous y fier : elle est rédigée par un modèle
  de langage.
- Ne collez pas de document confidentiel que les membres de l'espace ne
  doivent pas voir, et jamais de secret.

## En cas de problème

| Ce que vous voyez | Cause probable | Que faire |
| --- | --- | --- |
| Un espace attendu manque dans **Spaces** | Vous n'y avez pas accès. | Adressez-vous à votre administrateur ou à une personne qui gère l'espace. |
| **Read only** à côté du titre | Vous n'avez que **Read**. | Demandez **Read + write** si vous devez contribuer. |
| Votre assistant ne voit pas, ou ne peut pas écrire, un espace visible dans le Portail | Son agent n'a pas accès à cet espace, ou seulement en **Read**. | Dans **Account → Agents**, cliquez sur **Manage** en face de l'agent, puis sur **Add space**. |
| La mention grise « Refresh failed · values from HH:MM » à côté du titre | Le Portail n'a pas pu actualiser ; les valeurs affichées datent de cette heure. | Patientez, ou rechargez la page. |
| **Paused** sur **Overview** | L'actualisation en direct a échoué trois fois de suite. | Rechargez la page. Si cela persiste, contactez votre administrateur. |
| Une valeur affiche « — » | Hivemind ne l'a pas communiquée. Cela ne signifie pas zéro. | Rien à faire. |

Pour tout autre problème : `<support-contact>`.

## Pour continuer

- [Votre espace personnel](personal-space.md)
- [Questions fréquentes](faq.md)
