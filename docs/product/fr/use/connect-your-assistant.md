# Connecter votre assistant

Connecter votre propre assistant à l'instance Hivemind de votre organisation.

*English: [read this page in English](../../use/connect-your-assistant.md).*

Hivemind utilise un standard ouvert pour les outils des assistants, le Model
Context Protocol (MCP). Les assistants qui acceptent des connecteurs
personnalisés peuvent l'utiliser. Une fois connecté, votre assistant peut lire
et écrire dans les espaces que vous lui ouvrez.

## Avant de commencer

- [Connectez-vous](sign-in.md) une première fois au Portail, pour vérifier
  que votre compte fonctionne.
- Demandez à votre administrateur quels assistants votre organisation prend
  en charge, et laquelle des deux façons décrites ci-dessous vous concerne.
- L'adresse du connecteur, que vous communique votre administrateur, par
  exemple `https://hivemind.example.org/mcp`.
- Un abonnement à votre assistant qui autorise les connecteurs
  personnalisés. Cela dépend de l'éditeur de l'assistant et de votre formule,
  pas de Hivemind.

Les assistants hébergés comme Claude ou ChatGPT joignent Hivemind depuis les
serveurs de leur éditeur, pas depuis votre ordinateur. Votre administrateur
doit avoir ouvert ce chemin ; sinon, la connexion échoue quoi que vous
fassiez.

Il existe deux façons de se connecter :

- **Votre organisation a connecté Claude pour vous** (Claude Auto-connect).
  Vous n'avez rien à approuver sur une page Hivemind. Voir
  [Si votre organisation a configuré Claude pour vous](#if-your-organization-set-up-claude-for-you).
- **Vous ajoutez le connecteur vous-même** et l'approuvez sur une page
  Hivemind. Suivez les étapes ci-dessous.

Les outils de développement comme Claude Code ou Codex se connectent
autrement ; consultez [Connect an assistant](../../connect/index.md) (en
anglais) ou adressez-vous à votre administrateur.

## Étapes

1. Dans les réglages de votre assistant, ouvrez la section des connecteurs et
   ajoutez un connecteur personnalisé. Nommez-le `Hivemind` et collez
   l'adresse du connecteur. Laissez les options d'authentification par
   défaut, sauf si votre administrateur vous donne d'autres valeurs.
2. Lancez la connexion. Votre navigateur ouvre une page Hivemind. Si vous
   n'êtes pas connecté, elle s'intitule **Sign in to connect** suivi du nom
   de l'assistant, et indique que l'assistant « wants to connect to your
   Hivemind memory ».
3. Connectez-vous avec le bouton de votre organisation, par exemple
   **Continue with Google**, ou avec **Sign in with email** pour un compte
   Hivemind. Hivemind ne reçoit jamais votre mot de passe Claude ou OpenAI.
4. Sur la page intitulée **Connect** *(assistant)* **to Hivemind**, vérifiez
   que **Signed in as** affiche bien votre adresse e-mail.
5. Choisissez l'agent sous lequel l'assistant agira. Un *agent* est le nom
   sous lequel l'assistant écrit dans Hivemind.
    - Pour en créer un, gardez le champ **New agent** et remplacez le nom
      proposé, `MCP client`, par un nom que vous reconnaîtrez, par exemple
      `Claude sur mon portable`.
    - Sous **Spaces**, chaque espace auquel vous avez accès est listé par son
      identifiant, suivi de l'accès que l'assistant recevrait (`read`,
      `write`). Tous sont cochés. Décochez ceux que cet assistant ne doit pas
      utiliser. Votre espace personnel est l'identifiant qui commence par
      `p_`.
    - Si vous avez déjà un agent, il apparaît plus bas avec ses espaces et un
      bouton **Use this agent**. Cet agent conserve exactement les accès
      qu'il possède déjà.
6. Cliquez sur **Allow**, ou sur **Use this agent**. **Deny** refuse la
   connexion.
7. Votre navigateur revient à l'assistant, qui indique désormais que
   Hivemind est connecté.

Hivemind ne donne jamais à la connexion plus de droits que vous n'en avez, ni
aucun droit d'administration, et le vérifie à chaque requête. Dans ces
limites, l'assistant peut copier ce qu'il lit dans un espace vers tout espace
où il peut écrire : ne cochez que les espaces dont il a besoin, et lisez
[Votre assistant peut copier une information entre espaces](personal-space.md#votre-assistant-peut-copier-une-information-entre-espaces).
La connexion dure une période fixée par votre organisation ; ensuite,
l'assistant vous demande de vous reconnecter et d'approuver de nouveau.

<a id="if-your-organization-set-up-claude-for-you"></a>

## Si votre organisation a configuré Claude pour vous

Avec Claude Team ou Enterprise, votre administrateur peut ajouter Hivemind
pour toute l'organisation grâce à Claude Auto-connect. Dans ce cas :

- Vous activez le connecteur Hivemind dans Claude en suivant les consignes de
  votre organisation. Aucune page de connexion Hivemind n'apparaît.
- Claude agit au travers d'un agent dédié nommé `claude-auto-connect` et
  utilise vos droits **actuels** de lecture et d'écriture. Une modification
  de vos droits s'applique dès sa requête suivante.
- Hivemind vous reconnaît grâce à l'adresse e-mail que Claude transmet. Elle
  doit correspondre à votre compte Hivemind : l'adresse enregistrée par votre
  administrateur pour un compte Hivemind, ou celle confirmée par la connexion
  de votre organisation. Avec un compte d'organisation, connectez-vous une
  fois au Portail avant d'essayer.

## Vérifier

- Demandez à votre assistant : « Quels espaces Hivemind vois-tu ? » Il cite
  les espaces que vous avez autorisés.
- Dans le Portail, ouvrez **Account**, puis **Agents** : l'agent créé y
  figure. Dans l'onglet **Personal space**, la section **Active agent
  credentials** liste sa connexion.

<a id="disconnect"></a>

## Déconnecter

- Retirez ou déconnectez le connecteur dans votre assistant.
- Se déconnecter du Portail ne déconnecte **pas** l'assistant.
- Pour couper l'accès côté Hivemind, ouvrez **Account → Agents**, cliquez sur
  **Manage** en face de l'agent, puis sur **Delete agent**, et confirmez
  votre identité quand le Portail le demande. Cela révoque ses connexions et
  ses accès ; ses notes restent dans les espaces.
- L'agent `claude-auto-connect` ne peut pas être supprimé ainsi : adressez-vous
  à votre administrateur.

## En cas de problème

| Ce que vous voyez | Cause probable | Que faire |
| --- | --- | --- |
| Une page Hivemind **This connection cannot be completed**, avec une référence comme `invalid_client` | Votre organisation n'autorise pas cet assistant, ou les réglages du connecteur ne correspondent pas à ce qu'elle attend. | Transmettez la référence à votre administrateur. |
| **Allow** est grisé et la liste **Spaces** est vide | Vous n'avez encore aucun espace. | Demandez un accès à votre administrateur. |
| L'assistant ne parvient pas à joindre le serveur | Les serveurs de l'éditeur ne peuvent pas atteindre votre Hivemind. | Contactez votre administrateur ; vous ne pouvez pas le corriger de votre côté. |
| Hivemind vous demande de vous reconnecter avant d'approuver | Votre dernière connexion date de plus d'une dizaine de minutes. | Reconnectez-vous ; vous revenez à la même demande. |
| L'assistant indique que l'accès à un espace est refusé | Cet agent n'a pas reçu cet espace. | Dans **Account → Agents**, cliquez sur **Manage** en face de l'agent, puis sur **Add space**. Vous ne pouvez transmettre que les droits que vous détenez. |
| L'assistant demande à se reconnecter au bout de quelques jours | La connexion approuvée a atteint sa durée limite. | Approuvez-la de nouveau. |
| Claude Auto-connect ne fonctionne pas pour vous | Votre adresse e-mail Claude ne correspond pas à votre compte Hivemind, ou vous ne vous êtes jamais connecté avec votre compte d'organisation. | Connectez-vous une fois au Portail, puis réessayez. Si le problème persiste, contactez votre administrateur. |

Pour tout autre problème : `<support-contact>`.

## Pour continuer

- [Votre espace personnel](personal-space.md)
- [Espaces partagés](shared-spaces.md)
- [Importer la mémoire de votre assistant](import-memory.md)
