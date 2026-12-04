# Se connecter

Vous connecter pour la première fois au Portail de l'instance Hivemind de votre organisation.

*English: [read this page in English](../../use/sign-in.md).*

## Avant de commencer

- L'adresse du Portail, que vous communique votre administrateur, par exemple
  `https://hivemind.example.org/`.
- La méthode de connexion retenue par votre organisation. Votre administrateur
  vous l'indique :
    - **Votre compte d'organisation** (authentification unique). La carte de
      connexion affiche un bouton du type **Continue with Google**.
    - **Un compte Hivemind**, avec votre adresse e-mail, un mot de passe et
      une application d'authentification. Votre administrateur vous envoie un
      **accès d'initialisation** (*setup access*) à usage unique, valable
      24 heures.
- Pour un compte Hivemind : une application d'authentification sur votre
  téléphone, n'importe laquelle qui gère les codes temporels (TOTP), et un
  endroit sûr pour conserver vos codes de secours, par exemple un
  gestionnaire de mots de passe.

Le Portail est en anglais. Ce guide reprend ses libellés exactement tels
qu'ils s'affichent.

## Étapes

### Avec votre compte d'organisation

1. Ouvrez l'adresse du Portail dans votre navigateur.
2. Cliquez sur le bouton de connexion de votre organisation, par exemple
   **Continue with Google**. Si la carte propose aussi un formulaire par
   e-mail, ces boutons se trouvent sous la mention **or sign in with your
   organization**.
3. Connectez-vous sur la page de votre organisation, comme d'habitude.
4. Vous revenez sur le Portail, déjà connecté.

### Avec un compte Hivemind, la première fois

1. Ouvrez l'adresse du Portail et cliquez sur **First time here? Set up your
   account**. C'est là que va votre accès d'initialisation. La page n'a rien d'autre
   à ouvrir : la personne qui a déployé le serveur a sa propre page pour sa
   propre configuration.
2. Collez l'accès d'initialisation dans **Setup access**, exactement tel que
   vous l'avez reçu.
3. Choisissez votre mot de passe dans **New password** (12 caractères au
   moins) et saisissez-le de nouveau dans **Repeat the password**. Vous seul
   le connaissez : votre administrateur ne peut pas le voir.
   Cliquez sur **Continue**.
4. Sur l'écran **Set up your authenticator**, scannez le QR code avec votre
   application d'authentification. Si vous ne pouvez pas le scanner, ouvrez
   **Can’t scan? Enter the setup key instead** et saisissez la clé dans votre
   application, comme compte à code temporel.
5. Saisissez le code à six chiffres affiché par l'application dans **Code
   from your authenticator**, puis cliquez sur **Confirm authenticator**.
   Restez sur la page jusqu'à cette confirmation : votre accès
   d'initialisation est déjà consommé, et si vous quittez maintenant, votre
   administrateur devra réinitialiser votre accès.
6. Sur l'écran **Save your recovery codes**, rangez les codes en lieu sûr et
   privé. Ils ne s'affichent qu'une fois, et chacun ne sert qu'une fois.
   Cochez **I have saved these recovery codes**, puis cliquez sur
   **Continue**.

### Avec un compte Hivemind, les fois suivantes

1. Saisissez votre **Email** et votre **Password**, puis cliquez sur
   **Sign in with email**.
2. Sur l'écran **Enter your code**, saisissez le code à six chiffres de votre
   application dans **Authenticator code** et cliquez sur **Continue**.

Si vous n'avez plus votre application d'authentification, cliquez sur
**Use a recovery code instead** et saisissez l'un de vos codes de secours. Le
Portail vous demande ensuite de configurer une nouvelle application, comme le
premier jour.

### Se déconnecter

- Pour quitter ce navigateur, cliquez sur **Sign out**, affiché avec votre
  nom dans la navigation du Portail.
- Pour fermer toutes les sessions du Portail de votre compte, sur tous vos
  appareils, ouvrez **Account**, puis l'onglet **Security**, et cliquez sur
  **Sign out of all sessions**. Les connexions de vos agents et votre mémoire
  enregistrée ne sont pas touchées.

## Vérifier

- Le Portail s'ouvre avec **Home**, **Spaces** et **Account** dans sa
  navigation.
- Dans **Account → Security**, la carte **Sign-in** affiche votre adresse
  e-mail et, sous **This session**, la méthode utilisée.

La connexion ne donne, à elle seule, aucun accès. Si **Spaces** est vide, votre
administrateur ne vous a encore ouvert aucun espace partagé ; votre espace
personnel est décrit dans [Votre espace personnel](personal-space.md).

## En cas de problème

| Ce que vous voyez | Cause probable | Que faire |
| --- | --- | --- |
| **Sign-in refused** : « Check your email and password. After several failed attempts this account is locked for a few minutes. » | Une faute de frappe, ou trop de tentatives. | Vérifiez les deux champs. Après plusieurs échecs, patientez quelques minutes avant de réessayer. |
| **Not accepted** après la saisie d'un code | Le code a changé, a déjà servi, ou l'horloge de votre téléphone est fausse. | Saisissez le code affiché à l'instant. Réglez l'heure de votre téléphone en automatique. |
| « This setup access was refused. » | L'accès d'initialisation a déjà servi, a été remplacé ou date de plus de 24 heures. | Demandez-en un nouveau à votre administrateur. |
| Vous avez quitté la page avant **Confirm authenticator**, ou perdu à la fois votre application et vos codes de secours. | Vous ne pouvez ni terminer ni récupérer l'initialisation seul. | Demandez à votre administrateur de réinitialiser votre accès. |
| « Local sign-in is not available on this deployment. » | Votre organisation n'utilise que sa propre connexion. | Utilisez le bouton de votre organisation. |
| « Sign-in could not start. Try again or contact your operator. » | La connexion de l'organisation n'a pas répondu. | Réessayez dans un instant, puis contactez votre administrateur. |
| « Hivemind could not be reached. Check your connection and try again. » | Hivemind est injoignable depuis votre poste. | Vérifiez votre connexion, ou s'il faut être sur le réseau de votre organisation ou son VPN. |
| Le Portail vous demande de vous reconnecter. | Votre session a pris fin : déconnexion générale, inactivité trop longue, ou durée maximale fixée par votre organisation atteinte. | Reconnectez-vous. |

Pour tout autre problème : `<support-contact>`.

## Pour continuer

- [Connecter votre assistant](connect-your-assistant.md)
- [Votre espace personnel](personal-space.md)
