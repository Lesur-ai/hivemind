# Guide utilisateur

Ce que Hivemind fait pour vous et comment l'utiliser avec votre assistant sur l'instance de votre organisation.

*English: [read this page in English](../../use/index.md).*

Ce guide s'adresse aux membres d'une organisation qui utilise déjà Hivemind.
Aucune compétence technique n'est nécessaire, et vous n'aurez jamais à taper
de commande : un navigateur web et l'assistant IA que vous utilisez déjà
suffisent.

Les adresses de cette page, comme `https://hivemind.example.org/`, sont des
exemples. Votre administrateur vous communique la véritable adresse du
Hivemind de votre organisation ; il peut aussi vous remettre une version de ce
guide déjà complétée.

## Ce qu'est Hivemind

Les assistants IA oublient. Chaque nouvelle conversation repart de zéro, et ce
qu'un assistant a appris reste enfermé dans cet outil. Hivemind est une
mémoire partagée, extérieure à tout assistant. Votre assistant y écrit de
courtes notes pendant que vous travaillez, puis les relit lors d'une
conversation suivante, ou depuis un autre outil.

Hivemind ne remplace pas votre assistant. C'est le carnet que tient votre
assistant, et que vous pouvez ouvrir et lire vous-même dans une page web
appelée le **Portail**.

## Ce qu'il retient, et pourquoi

La mémoire est rangée dans des **espaces**. Un espace est une mémoire avec sa
propre liste d'accès. Vous en rencontrerez de deux sortes :

- **Votre espace personnel** : une mémoire privée sur vous, vos préférences et
  vos activités en cours. Hivemind le refuse aux autres membres de votre
  organisation. Un assistant que vous autorisez sur cet espace et sur un
  espace partagé peut toutefois copier ce qu'il y lit ; les règles exactes et
  leurs limites sont décrites dans [Votre espace personnel](personal-space.md).
- **Les espaces partagés** : la mémoire d'une équipe ou d'un projet, lisible
  par les personnes et les agents qui y ont reçu un accès. Voir
  [Espaces partagés](shared-spaces.md).

Dans chaque espace, Hivemind tient trois sortes de mémoire, présentées par le
Portail sous forme d'onglets :

| Onglet | Contenu |
| --- | --- |
| **Short** | Les notes récentes écrites par les assistants : une décision, une préférence, une question encore ouverte. |
| **Mid** | Une synthèse ordonnée : un ensemble de documents que Hivemind réécrit régulièrement à partir des notes. C'est ce qu'un assistant lit d'habitude au début d'une nouvelle conversation. |
| **Long** | Des connaissances reliées entre elles, construites à partir de cette synthèse et de documents, qui aident un assistant à retrouver une information par le sens. |

Hivemind conserve ce que votre assistant choisit d'écrire, en général parce
que vous avez dit quelque chose qui mérite d'être retenu, ou parce que vous le
lui avez demandé. Hivemind ne capte pas vos conversations de lui-même, mais un
assistant peut écrire tout ce qu'on lui demande, ou ce qu'il choisit : vous
pouvez lire chaque note dans le Portail. Vous ne saisissez jamais de note
vous-même : vous le dites à votre assistant, qui écrit la note sous le nom de
son agent. Ainsi, on sait toujours quel agent a écrit chaque note.

## Ce qu'il ne fait pas

- Il ne vérifie pas qu'une note est exacte. La synthèse est rédigée par un
  modèle de langage à partir des notes ; relisez-la quand l'enjeu le justifie.
- Ce n'est pas un endroit pour les mots de passe, codes d'accès ou autres
  secrets. Ne demandez jamais à votre assistant d'en retenir un.

## Pour commencer

1. [Connectez-vous](sign-in.md) au Portail de votre organisation.
2. [Connectez votre assistant](connect-your-assistant.md) à Hivemind.
3. Découvrez [votre espace personnel](personal-space.md) et les
   [espaces partagés](shared-spaces.md) auxquels vous avez accès.

Vous pouvez aussi [transférer ce que Claude ou ChatGPT retient déjà de
vous](import-memory.md). Si quelque chose vous semble anormal, consultez les
[questions fréquentes](faq.md).

## À qui s'adresser

Votre administrateur fait fonctionner Hivemind pour votre organisation, crée
les comptes et décide qui peut utiliser quel espace. Contact :
`<support-contact>`.
