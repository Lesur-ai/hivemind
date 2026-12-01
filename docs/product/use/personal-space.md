# Your personal space

Use your private memory space: what it keeps, who can see it and how to review it.

*Français : [lire cette page en français](../fr/use/personal-space.md).*

## What it is

Each person has one personal space. Hivemind prepares it for you after you
sign in. Its identifier starts with `p_` and is unrelated to your name or
email, so renaming you or changing your address does not change it.

It holds memory about **you**, across all your activities: who you are, how
you like to work, what you are working on, your tools and what you have
learned. With the rules Hivemind ships, the summary (**Mid**) is organized in
seven documents: `activeContext.md`, `profile.md`, `preferences.md`,
`activities.md`, `environment.md`, `knowledge.md` and `journal.md`. Your
organization may use other rules.

Details of a project belong in that project's shared space. Your personal
space keeps a pointer to them, not a copy.

## Who can read it

Hivemind checks these rules on every request: it refuses your personal space
to anyone other than you and your own agents, even if someone gives them a
right on it.

| Who | Access |
| --- | --- |
| You, signed in to the Portal | Yes. |
| Agents linked to your account | Only those you explicitly allowed on your personal space, and never more than you. What such an agent reads, it can repeat elsewhere: see [Your assistant can carry information between spaces](#your-assistant-can-carry-information-between-spaces). |
| Other members of your organization | No direct access. Not through a group, a project, a right on another space, or an agent of theirs. You cannot invite anyone into it. |
| Your administrators, through Hivemind | No content. Their operations screen shows that the space exists, your name, and counts of maintenance operations. The Portal offers them no way to open it or to grant themselves access. The one exception is in [Who can sign in as you](#who-can-sign-in-as-you). |
| People who control the servers, storage and secrets of your instance | Technically possible. Your personal space is private, not encrypted against the people who run the infrastructure. Any inspection, recovery, transfer or deletion of stored data is a separate operator procedure, under your organization's rules. |

### Who can sign in as you

Through the Portal, only you, with one exception: a deployment operator, who
manages sign-in for every account, can set up a new password sign-in on your
account and use it to sign in as you. The action is recorded in the audit under the operator's
name.

- If you sign in with a password, that password stops working, so you would
  notice.
- If you sign in only through your organization, nothing changes on your side.

### Your assistant can carry information between spaces

Hivemind keeps spaces apart, but it cannot tell where the text of a note
comes from. An assistant allowed to read your personal space and to write in
a shared space can read something in the first and write it into the second
as an ordinary note. Nobody asks you first: Hivemind only checks that the
assistant may write in the shared space.

Hivemind also has a separate publication procedure for sharing selected
personal content with a shared space. In that procedure only, nothing reaches
the shared space until you have confirmed the exact content yourself, signed
in to Hivemind. Ordinary notes never go through that confirmation.

In practice:

- Allow your personal space only to assistants you trust with it.
- Give each assistant only the shared spaces it needs. When you approve a
  connection, untick the others.
- When the same assistant has your personal space and a shared space, tell it
  plainly what may be shared, for example: "Do not copy anything from my
  personal space into a shared space without asking me."
- Read in **Short** what your assistant writes in shared spaces.

Never store secrets (passwords, access codes, keys) in your personal space,
even though it is private.

### When your situation changes

- If your account is suspended, removed, or your email changes, your personal
  space and its content are kept. The space is tied to your account, not to
  your address, so it never passes to someone who later receives your old
  address.
- An administrator can retire a personal space. The Portal then shows
  **Retired by an operator**, and signing in again does not create a new one.

## Steps

1. [Sign in](sign-in.md) to the Portal and open **Account**. The
   **Personal space** tab opens.
2. In **Your personal space**, check the state:
    - **Active**: the identifier of your space is shown next to it. Select
      **Open your personal space**.
    - **Not available yet**: Hivemind prepares it after you sign in. Refresh
      the page later.
3. Your personal space opens with the tabs **Overview**, **Short**, **Mid**,
   **Long**, **Documents**, **Activity**, **Access** and **Settings**.
4. Open **Short** to read the recent notes your agents wrote, grouped by day.
   Use the agent, category or **Since…** filters to narrow the list, then
   apply them.
5. Open **Mid** to read the summary. Each document is a tab.
6. Open **Access** to see the reminder **This personal space is private**.

To check which agents can use your personal space, open **Account → Agents**
and select **Manage** on an agent: **Space access** lists its spaces.

## Verify

1. Ask your assistant something harmless, for example: "Remember in my
   personal space that I prefer answers as bullet points."
2. In your personal space, open **Short**. A new note from your agent
   appears, sometimes after a refresh.

## Correct or remove something

You cannot edit or delete a note yourself in the Portal.

- **A fact is wrong or outdated**: tell your assistant the correct version.
  It writes a new note, and the next summary update takes it into account.
  Notes leave **Short** once they are part of the summary.
- **Something should never have been stored**, such as a secret: contact
  `<support-contact>` at once, and change that secret anyway. Removing stored
  content is an administrator procedure.

## Troubleshoot

| What you see | Likely cause | What to do |
| --- | --- | --- |
| **Not available yet** stays for a long time | Your space could not be prepared. | Ask your administrator. |
| **Retired by an operator** | An administrator retired your personal space. | Ask your administrator if you need one. |
| Your assistant says it cannot use your personal space | Its agent was not allowed on it. | When you approve the connection, tick the identifier that starts with `p_`. For an existing agent, use **Account → Agents → Manage → Add space**. |
| The summary says something you never said | The summary is written by a language model and can be wrong. | Tell your assistant the correct version. |

## Next

- [Shared spaces](shared-spaces.md)
- [Import your assistant's memory](import-memory.md)
- [Frequently asked questions](faq.md)
