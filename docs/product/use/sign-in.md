# Sign in

Sign in for the first time to the Portal of your organization's Hivemind instance.

*Français : [lire cette page en français](../fr/use/sign-in.md).*

## Before you start

- The Portal address, given by your administrator, for example
  `https://hivemind.example.org/`.
- Which of the two sign-in methods your organization uses. Your administrator
  tells you:
    - **Your organization account** (single sign-on). The sign-in card shows
      a button such as **Continue with Google**.
    - **A Hivemind account** with your email, a password and an authenticator
      app. Your administrator sends you a one-use **setup access**. It works
      once and lasts 24 hours.
- For a Hivemind account: an authenticator app on your phone, any app that
  supports time-based codes (TOTP), and a safe place to keep recovery codes,
  such as a password manager.

The Portal is in English. This guide quotes its labels exactly as they appear.

## Steps

### With your organization account

1. Open the Portal address in your browser.
2. Select the button for your organization's sign-in, for example
   **Continue with Google**. When the card also offers an email form, these
   buttons are under **or sign in with your organization**.
3. Sign in on your organization's page as you usually do.
4. You come back to the Portal, already signed in.

### With a Hivemind account, the first time

1. Open the Portal address and select **First time here? Set up your
   account**. Your setup access goes there. The page has nothing else to open: the
   person who deployed the server has their own page for their own setup.
2. Paste the setup access in **Setup access**, exactly as you received it.
3. Choose your password in **New password** (12 characters or more) and type
   it again in **Repeat the password**. Only you know it: your administrator
   cannot see it. Select **Continue**.
4. On **Set up your authenticator**, scan the QR code with your authenticator
   app. If you cannot scan it, open **Can’t scan? Enter the setup key
   instead** and type the key in your app as a time-based account.
5. Type the six-digit code your app shows in **Code from your
   authenticator**, then select **Confirm authenticator**. Stay on the page
   until this step is confirmed: your setup access is already used, and if you
   leave now your administrator has to reset your access.
6. On **Save your recovery codes**, store the codes somewhere safe and
   private. They are shown only once, and each one works once. Tick
   **I have saved these recovery codes**, then select **Continue**.

### With a Hivemind account, the next times

1. Enter your **Email** and **Password**, then select **Sign in with email**.
2. On **Enter your code**, type the six-digit code from your authenticator
   app in **Authenticator code** and select **Continue**.

If you no longer have your authenticator, select **Use a recovery code
instead** and type one of your saved codes. The Portal then asks you to set up
a new authenticator, as on the first day.

### Sign out

- To leave this browser, select **Sign out**, shown with your name in the
  Portal navigation.
- To end every Portal session of your account, on every device, open
  **Account**, then the **Security** tab, and select **Sign out of all
  sessions**. Your agents' connections and your stored memory are not
  affected.

## Verify

- The Portal opens with **Home**, **Spaces** and **Account** in its
  navigation.
- In **Account → Security**, the **Sign-in** card shows your email and, under
  **This session**, the method you used.

Signing in gives you no access by itself. If **Spaces** is empty, your
administrator has not given you access to a shared space yet; your personal
space is described in [Your personal space](personal-space.md).

## Troubleshoot

| What you see | Likely cause | What to do |
| --- | --- | --- |
| **Sign-in refused**: "Check your email and password. After several failed attempts this account is locked for a few minutes." | A typing mistake, or too many attempts. | Check both fields. After several failures, wait a few minutes before trying again. |
| **Not accepted** after typing a code | The code changed, was already used, or your phone's clock is wrong. | Type the code your app shows now. Set your phone's time to automatic. |
| "This setup access was refused." | The setup access was already used, replaced, or is older than 24 hours. | Ask your administrator for a new one. |
| You left the page before **Confirm authenticator**, or lost both your authenticator and your recovery codes. | Your setup cannot be finished or recovered by you alone. | Ask your administrator to reset your access. |
| "Local sign-in is not available on this deployment." | Your organization uses only its own sign-in. | Use the organization button. |
| "Sign-in could not start. Try again or contact your operator." | The organization sign-in did not answer. | Try again in a moment, then contact your administrator. |
| "Hivemind could not be reached. Check your connection and try again." | No network path to Hivemind. | Check your connection, or whether you must be on your organization's network or VPN. |
| The Portal asks you to sign in again. | Your session ended: you signed out everywhere, stayed inactive too long, or reached the maximum session length set by your organization. | Sign in again. |

Anything else: contact `<support-contact>`.

## Next

- [Connect your assistant](connect-your-assistant.md)
- [Your personal space](personal-space.md)
