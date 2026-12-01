# Reuse this guide for your users

How an administrator adapts and distributes this user guide for their own instance.

The user guide (this **Use** section, in English and in French) is written so
that you can hand it to the members of your organization. It contains no
command line. Deployment-specific values appear as placeholders that you
replace once. The steps below edit documents only; they change nothing on your
instance.

## Before you start

- The source of the guide: the Markdown files of the user guide pages in the
  [Hivemind repository](https://github.com/Lesur-ai/hivemind), English pages
  under `docs/product/use/` and French pages under `docs/product/fr/use/`.
  You can also copy the text from the published pages into your own wiki or
  intranet.
- The values of your instance, listed below.
- Someone who can validate a privacy notice for your organization.

## Placeholders to replace

| Placeholder | Pages | Replace with |
| --- | --- | --- |
| `https://hivemind.example.org/` | User guide, Sign in | The Portal address your users open. |
| `https://hivemind.example.org/mcp` | Connect your assistant | The connector address: the Portal address followed by `/mcp`. |
| `<support-contact>` | Every page | The team, address or channel users contact. |
| `<space-id>` | Shared spaces | The identifier of a real shared space, or a generic wording. |
| **Continue with Google** (example) | Sign in, Connect your assistant | The button your users actually see. For Google it reads **Continue with Google**; for another provider it reads **Continue with** followed by the provider's host name, for example **Continue with idp.example.org**. |

Then remove the **Addresses on this page** box from the user guide's first
page, since the addresses are now yours.

## What to adapt

- **Sign-in method.** On the sign-in page, keep only the method your
  organization uses: organization account, Hivemind account with
  authenticator, or both.
- **Assistants.** Say which assistants you support and give the exact menu
  path for adding a custom connector in each, for your subscription. The guide
  stays generic because vendors change these screens.
- **Claude Auto-connect.** Keep its section only if you configured it for
  your Claude organization
  ([Connect a Claude organization](../connect/claude-organization.md)). If you rely on it alone, you can drop the
  approval steps.
- **Network.** Say whether users must be on your network or VPN to open the
  Portal.
- **Time limits.** The guide says sessions and approved connections last "a
  period set by your organization". You can state your actual durations.
- **Personal memory rules.** If you replaced the personal rules Hivemind
  ships, update the list of seven summary documents on the personal-space
  page.
- **Memory import.** Keep the [import page](import-memory.md) only if you
  allow members to import their Claude or ChatGPT memory.
- **Screenshots.** You may add screenshots of your own instance. Use
  fictional people, spaces and notes.

## Licence

Hivemind and this documentation are distributed under the
[Apache License 2.0](https://github.com/Lesur-ai/hivemind/blob/main/LICENSE).
It lets you copy, modify and redistribute the guide, internally or publicly,
including for commercial use, provided that you:

- give recipients a copy of the licence, or a link to it;
- keep the existing copyright and attribution notices;
- state clearly that you changed the files.

The licence grants no right to use the Hivemind name or logos beyond
describing where the text comes from: do not present your copy as the
official Hivemind documentation. This summary is not legal advice; the
licence text prevails.

A suitable attribution line for your copy:

> Adapted from the Hivemind user guide (https://github.com/Lesur-ai/hivemind),
> Apache License 2.0. Modified by `<organization-name>` for its own instance.

## Privacy notice template

Users should know what is stored about them before they connect an
assistant. Complete this template with your legal or data-protection
contact, then link it from the user guide's first page and from the FAQ.

> **Hivemind at `<organization-name>`: privacy notice**
>
> **Who is responsible.** `<organization-name>` runs Hivemind for its
> members. Contact: `<privacy-contact>`.
>
> **What is stored.** Your account (email, display name, sign-in method,
> session records). The notes your AI assistant writes in Hivemind, the
> summaries built from them, and the documents added to spaces. A record of
> security-relevant actions, such as sign-ins and access changes.
>
> **Why.** To give your assistants a memory that persists between
> conversations and that your team can share. `<legal-basis>`.
>
> **Who can read it.** Shared spaces: the people and agents given access to
> each space. Your personal space: you and the agents you allow; Hivemind
> refuses it to every other member. Administrators have no access to its
> content through Hivemind, except a deployment operator who sets up a new
> password sign-in on your account to sign in as you, which is audited. An agent
> you allow on your personal space and on a shared space can copy what it
> reads into that shared space, without asking you. The people who run the
> servers can technically reach stored data; they do so only
> `<operator-access-conditions>`.
>
> **Your assistant's vendor.** What you tell your assistant, and what it
> reads from Hivemind, also passes through that vendor (`<assistant-vendors>`)
> under its own terms.
>
> **Where.** Data is hosted `<hosting-location>`.
>
> **How long.** `<retention-period>`. Your personal space is kept after your
> account is suspended or removed until `<deletion-rule>`.
>
> **Your rights.** To access, correct or delete your data, contact
> `<privacy-contact>`. `<applicable-rights>`.

## Steps

1. Copy the user guide pages, in English, French or both.
2. Replace every placeholder in the table above.
3. Apply the adaptations that concern you.
4. Add the attribution line and a link to the licence.
5. Complete the privacy notice and link it.
6. Ask one colleague to follow the guide on your instance, alone, from the
   first page to a note in their personal space.
7. Distribute the guide.

## Verify

- A search of your copy for `example.org` and for `<` finds no placeholder
  left, except in examples you chose to keep.
- The colleague of step 6 signed in, connected an assistant and saw a note in
  their personal space without asking you anything.

## Troubleshoot

| Symptom | Cause | Fix |
| --- | --- | --- |
| Users see a different button or label than the guide | Another sign-in provider, or another Hivemind version. | Quote the label they see. This guide matches Hivemind 1.7. |
| Users cannot add a custom connector | Their assistant subscription does not allow it. | Check the vendor's plan before promising the connection. |
| A linked page is missing in your copy | You did not copy every page. | Copy it, or remove the link. |

## Next

- [User guide](index.md)
- [Administer](../administer/identity-access.md)
