# Questions fréquentes

Des réponses courtes aux questions les plus fréquentes des utilisateurs.

*English: [read this page in English](../../use/faq.md).*

## Mémoire et confidentialité

### Hivemind enregistre-t-il mes conversations ?

Pas de lui-même. Hivemind ne conserve que les notes qu'écrit votre assistant,
en général parce que vous avez dit quelque chose qui mérite d'être retenu, ou
parce que vous le lui avez demandé. Un assistant peut écrire tout ce qu'on lui
demande, ou ce qu'il choisit : relisez vos notes dans le Portail de temps en
temps.

### Mes collègues peuvent-ils lire mon espace personnel ?

Pas directement. Hivemind le refuse à tout autre membre, quels que soient son
groupe, ses projets ou ses droits, et vous ne pouvez y inviter personne. En
revanche, un assistant que vous autorisez sur votre espace personnel et sur
un espace partagé peut copier ce qu'il lit dans cet espace partagé, où vos
collègues pourront le lire. Voir
[Qui peut le lire](personal-space.md#qui-peut-le-lire).

### Mon administrateur peut-il lire mon espace personnel ?

Pas au travers de Hivemind : le Portail n'offre aux administrateurs aucun
moyen d'en ouvrir le contenu ni de s'y donner accès. Ils voient qu'il existe,
à qui il appartient, et des compteurs de maintenance. Seule exception : un
opérateur de déploiement peut créer une nouvelle connexion par mot de passe
sur votre compte et se connecter en votre nom ; voir
[Qui peut se connecter en votre nom](personal-space.md#qui-peut-se-connecter-en-votre-nom).
Il n'est pas chiffré vis-à-vis des personnes qui exploitent les serveurs et le
stockage : qui les maîtrise peut techniquement atteindre les données
stockées, et cet accès est encadré par les règles de votre organisation.
Consultez la notice de confidentialité de votre organisation.

### J'ai confié à mon assistant ce que je n'aurais pas dû, un mot de passe par exemple

Prévenez immédiatement `<support-contact>`, et changez ce mot de passe ou ce
code dans tous les cas. Vous ne pouvez pas supprimer une note vous-même ;
retirer un contenu stocké relève d'une procédure d'administration.

### Puis-je écrire une note moi-même, sans mon assistant ?

Non. Dans Hivemind, une personne n'écrit jamais directement une note : vous
le dites à votre assistant, qui écrit la note sous le nom de son agent. Ainsi,
on sait toujours quel agent a écrit chaque note.

## Assistants

### Mon assistant ne s'est pas souvenu de quelque chose

Vérifiez dans cet ordre :

1. Hivemind est-il connecté et activé dans cette conversation ?
2. L'assistant a-t-il vraiment cherché ? Demandez-lui : « Consulte Hivemind
   avant de répondre. »
3. La note a-t-elle été écrite dans un autre espace que celui qu'il lit ?
   Regardez dans le Portail, dans **Short** ou **Mid** de chaque espace.
4. La note a-t-elle seulement été écrite ? Sinon, redites-le-lui et
   demandez-lui de le noter.

### J'utilise deux assistants. Partagent-ils la même mémoire ?

Oui, dès lors que les deux sont connectés et que leurs agents ont accès au
même espace. C'est tout l'intérêt de Hivemind.

### Je me suis déconnecté du Portail. Mon assistant est-il déconnecté ?

Non. Se déconnecter du Portail ne déconnecte pas votre assistant. Voir
[Déconnecter](connect-your-assistant.md#disconnect).

### Mon assistant me demande de me reconnecter à Hivemind

La connexion approuvée a une durée limite fixée par votre organisation.
Reconnectez-vous et approuvez-la de nouveau.

## Le Portail

### Pourquoi le Portail est-il en anglais ?

Le Portail de la version 1.7 n'existe qu'en anglais. Ce guide reprend ses
libellés tels qu'ils s'affichent.

### La synthèse contient une erreur

La synthèse (**Mid**) est rédigée par un modèle de langage à partir des
notes, et il peut mal les interpréter. Donnez la bonne version à votre
assistant pour qu'il écrive une nouvelle note. Dans un espace partagé,
prévenez aussi la personne qui gère l'espace.

### Il me manque un espace

Vous n'y avez pas accès. Adressez-vous à votre administrateur ou à une
personne qui gère l'espace. La connexion seule ne donne aucun accès.

### Que devient ma mémoire si je quitte l'organisation ?

Vos sessions et les accès de vos agents prennent fin. Votre espace personnel
et vos notes sont conservés ; leur sort ensuite dépend des règles de votre
organisation.

## Quand quelque chose ne va pas

Avant de contacter `<support-contact>`, notez :

- ce que vous faisiez, et l'heure ;
- la page sur laquelle vous étiez (copiez son adresse) ;
- le message exact, y compris toute **Reference** affichée sur une page
  Hivemind.

N'envoyez jamais un mot de passe, un code de secours ou un accès
d'initialisation, même au support.
