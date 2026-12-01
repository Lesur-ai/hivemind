# Shared spaces

Work in the spaces your team shares: read, write notes and understand your permissions.

*Français : [lire cette page en français](../fr/use/shared-spaces.md).*

A shared space is the memory of a team or a project. Everyone and every agent
with access reads the same notes and the same summary, whichever assistant
they use. A decision your colleague's assistant recorded yesterday is there
for yours today.

## Before you start

- You are [signed in](sign-in.md).
- Your administrator, or a colleague who manages the space, has given you
  access. Signing in alone gives access to no shared space.
- To work through your assistant, it is [connected](connect-your-assistant.md)
  and its agent was allowed on the space.

## Your access level

Each person and each agent gets one of three levels on a space. Each level
includes the one before it.

| Level | What it allows |
| --- | --- |
| **Read** | Read the notes, the summary and the connected knowledge. |
| **Read + write** | Also write notes, change the space description, and fold one's own notes into the summary. |
| **Manage** | Also run the space: change its rules, summarize everyone's notes, handle its backups, and share access with others. |

Most people and agents need **Read + write**. An agent never gets more than
the person it works for. The complete comparison is in
[Space access levels](../concepts/index.md#space-access-levels).

## Steps

1. Open **Spaces** in the Portal navigation. The list shows the spaces you
   can use, with who created them, their counts of notes, files and documents,
   and when they were last summarized. Your level is in the **Privilege**
   column: **Read**, **Read + write** or **Manage**.
2. Select a space. A **Read only** badge next to its title means you can read
   but not change anything.
3. **Overview** follows the space live: activity over the last 24 hours, the
   latest notes, and summary work in progress.
4. **Short** lists the notes waiting to be summarized, grouped by day. Filter
   by agent, category or **Since…**, then apply the filters.
5. **Mid** shows the summary, one tab per document.
6. **Long** and **Documents** show the connected knowledge and the documents
   it was built from.
7. To add something to the space, ask your assistant, for example: "Note in
   the `<space-id>` space that the client meeting moved to Thursday." The
   assistant writes the note under its own agent name.

Write in a shared space only what everyone with access may read. Personal
matters go to [your personal space](personal-space.md). An assistant that can
also read your personal space can bring personal information into a shared
space in an ordinary note, without asking you: tell it what may be shared.

## Verify

- After step 7, the note appears in **Short** and in the **Overview** feed,
  with your agent's name.
- In **Account → Personal space**, **Granted rights** lists the spaces your
  account can use and the rights on each.

## Good practice

- One fact per note, with its reason: "Launch moved to 12 March because the
  security review needs one more week, approved by the product lead."
- Say when something is still open, rather than letting the assistant guess.
- Read the summary before relying on it: it is written by a language model.
- Do not paste confidential material the space's members should not see,
  and never secrets.

## Troubleshoot

| What you see | Likely cause | What to do |
| --- | --- | --- |
| A space you expected is missing from **Spaces** | You have no access to it. | Ask your administrator or someone who manages the space. |
| **Read only** next to the title | You have **Read** only. | Ask for **Read + write** if you need to contribute. |
| Your assistant cannot see or write a space you can see in the Portal | Its agent has no access to that space, or only **Read**. | In **Account → Agents**, select **Manage** on the agent, then **Add space**. |
| A grey "Refresh failed · values from HH:MM" next to the title | The Portal could not refresh; the values shown date from that time. | Wait, or reload the page. |
| **Paused** on **Overview** | Live refresh failed three times in a row. | Reload the page. If it persists, contact your administrator. |
| A value shows "—" | Hivemind did not report it. It does not mean zero. | Nothing to do. |

Anything else: contact `<support-contact>`.

## Next

- [Your personal space](personal-space.md)
- [Frequently asked questions](faq.md)
