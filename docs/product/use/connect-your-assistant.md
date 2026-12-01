# Connect your assistant

Connect your own assistant to your organization's Hivemind instance.

*Français : [lire cette page en français](../fr/use/connect-your-assistant.md).*

Hivemind speaks an open standard for assistant tools, the Model Context
Protocol (MCP). Assistants that accept custom connectors can use it. Once
connected, your assistant can read and write the spaces you allow it to.

## Before you start

- [Sign in](sign-in.md) to the Portal once, to check that your account works.
- Ask your administrator which assistants your organization supports, and
  which of the two ways below applies to you.
- The connector address, given by your administrator, for example
  `https://hivemind.example.org/mcp`.
- An assistant plan that allows custom connectors. This depends on the
  assistant's vendor and your subscription, not on Hivemind.

Hosted assistants such as Claude or ChatGPT reach Hivemind from their
vendor's servers, not from your computer. Your administrator must have opened
that path; if they have not, the connection fails whatever you do.

There are two ways to connect:

- **Your organization connected Claude for you** (Claude Auto-connect). You
  approve nothing on a Hivemind page. See
  [If your organization set up Claude for you](#if-your-organization-set-up-claude-for-you).
- **You add the connector yourself** and approve it on a Hivemind page. Follow
  the steps below.

Developer tools such as Claude Code or Codex connect differently; see
[Connect an assistant](../connect/index.md) or ask your administrator.

## Steps

1. In your assistant's settings, open the connectors section and add a custom
   connector. Name it `Hivemind` and paste the connector address. Leave the
   authentication options at their defaults unless your administrator gives
   you other values.
2. Start the connection. Your browser opens a Hivemind page. If you are not
   signed in, it is titled **Sign in to connect** followed by the assistant's
   name, and says that the assistant "wants to connect to your Hivemind
   memory".
3. Sign in with your organization button, such as **Continue with Google**, or
   with **Sign in with email** for a Hivemind account. Hivemind never receives
   your Claude or OpenAI password.
4. On the page titled **Connect** *(assistant)* **to Hivemind**, check that
   **Signed in as** shows your email.
5. Choose which agent the assistant acts as. An *agent* is the name under
   which the assistant writes in Hivemind.
    - To create one, keep the **New agent** field, and replace its default
      name `MCP client` with a name you will recognize, such as
      `Claude on my laptop`.
    - Under **Spaces**, every space you can use is listed by its identifier,
      followed by the access the assistant would get (`read`, `write`). All
      are ticked. Untick the ones this assistant should not use. Your personal
      space is the identifier that starts with `p_`.
    - If you already have an agent, it is listed below with its spaces and a
      **Use this agent** button. That agent keeps exactly the access it
      already has.
6. Select **Allow**, or **Use this agent**. **Deny** refuses the connection.
7. Your browser returns to the assistant, which now shows Hivemind as
   connected.

Hivemind never gives the connection more than you have, nor administration
rights, and checks it on every request. Within those limits, the assistant
can copy what it reads in one space into any space it can write: tick only
the spaces it needs, and see
[Your assistant can carry information between spaces](personal-space.md#your-assistant-can-carry-information-between-spaces).
The connection lasts a period set by your organization; after it the
assistant asks you to sign in and approve again.

## If your organization set up Claude for you

On Claude Team or Enterprise, your administrator can add Hivemind for the
whole organization with Claude Auto-connect. Then:

- You turn the Hivemind connector on in Claude as your organization tells
  you. No Hivemind sign-in page appears.
- Claude acts through a dedicated agent named `claude-auto-connect` and uses
  your **current** read and write access. A change of your access applies at
  its next request.
- Hivemind recognizes you by the email Claude sends. It must match your
  Hivemind account: the address your administrator recorded for a Hivemind
  account, or the address your organization sign-in confirmed. For an
  organization account, sign in to the Portal once before you try.

## Verify

- Ask your assistant: "Which Hivemind spaces can you see?" It lists the
  spaces you allowed.
- In the Portal, open **Account**, then **Agents**: the agent you created is
  listed. Under the **Personal space** tab, **Active agent credentials** lists
  its connection.

## Disconnect

- Remove or disconnect the connector in your assistant.
- Signing out of the Portal does **not** disconnect the assistant.
- To cut access from the Hivemind side, open **Account → Agents**, select
  **Manage** on the agent, then **Delete agent**, and confirm your identity
  when the Portal asks. This revokes its connections and access; its notes
  stay in the spaces.
- The `claude-auto-connect` agent cannot be deleted this way: ask your
  administrator.

## Troubleshoot

| What you see | Likely cause | What to do |
| --- | --- | --- |
| A Hivemind page **This connection cannot be completed**, with a reference such as `invalid_client` | Your organization does not allow this assistant, or the connector settings differ from what it expects. | Send the reference to your administrator. |
| **Allow** is greyed out and the **Spaces** list is empty | You have no space yet. | Ask your administrator for access. |
| The assistant cannot reach the server | The vendor's servers cannot reach your Hivemind. | Contact your administrator; you cannot fix it from your side. |
| Hivemind asks you to sign in again before approving | Your last sign-in is more than about ten minutes old. | Sign in; you come back to the same request. |
| The assistant says access to a space is refused | This agent was not given that space. | In **Account → Agents**, select **Manage** on the agent, then **Add space**. You can only give access you hold yourself. |
| The assistant asks to reconnect after some days | The approved connection reached its time limit. | Approve again. |
| Claude Auto-connect does not work for you | Your Claude email does not match your Hivemind account, or you never signed in with your organization account. | Sign in to the Portal once, then try again. If it still fails, contact your administrator. |

Anything else: contact `<support-contact>`.

## Next

- [Your personal space](personal-space.md)
- [Shared spaces](shared-spaces.md)
- [Import your assistant's memory](import-memory.md)
