# User guide

What Hivemind does for you and how to use it with your assistant on an instance your organization runs.

*Français : [lire cette page en français](../fr/use/index.md).*

This guide is for members of an organization that already runs Hivemind. You
need no technical knowledge and no command line: a web browser and the AI
assistant you already use are enough.

Addresses on this page, such as `https://hivemind.example.org/`, are
examples. Your administrator gives you the real address of your organization's
Hivemind, and may hand you a copy of this guide where it is already filled in.

## What Hivemind is

AI assistants forget. Each new conversation starts from zero, and what one
assistant learned stays locked inside that tool. Hivemind is a shared memory
that sits outside any single assistant. Your assistant writes short notes into
it while you work, and reads them back in a later conversation, or from
another tool.

Hivemind does not replace your assistant. It is the notebook your assistant
keeps, and that you can open and read yourself in a web page called the
**Portal**.

## What it remembers, and why

Memory is organized in **spaces**. A space is one memory with its own
access list. You will meet two kinds:

- **Your personal space**: private memory about you, your preferences and your
  ongoing activities. Hivemind refuses it to other members of your
  organization. An assistant you allow on it and on a shared space can still
  copy what it reads there; see [Your personal space](personal-space.md) for
  the exact rules and their limits.
- **Shared spaces**: the memory of a team or a project, readable by the people
  and agents that were given access. See [Shared spaces](shared-spaces.md).

In each space, Hivemind keeps three kinds of memory, which the Portal shows as
tabs:

| Tab | What it holds |
| --- | --- |
| **Short** | Recent notes written by assistants: a decision, a preference, a question still open. |
| **Mid** | A tidy summary, a set of documents that Hivemind regularly rewrites from the notes. This is what an assistant usually reads at the start of a new conversation. |
| **Long** | Connected knowledge built from that summary and from documents, which helps an assistant find things by meaning. |

Hivemind keeps what an assistant decides to write, usually because you said
something worth remembering or asked it to remember. Hivemind does not capture
your conversations by itself, but an assistant can write whatever it is asked
to, or chooses to: you can read every note in the Portal. You never type notes
into Hivemind yourself: you tell your assistant, and the assistant writes the
note under its own agent name, so the record always shows which agent wrote
each note.

## What it does not do

- It does not check that a note is true. The summary is written by a language
  model from the notes; read it when it matters.
- It is not the place for passwords, access codes or other secrets. Never ask
  your assistant to remember one.

## Get started

1. [Sign in](sign-in.md) to the Portal of your organization.
2. [Connect your assistant](connect-your-assistant.md) to Hivemind.
3. Look at [your personal space](personal-space.md) and the
   [shared spaces](shared-spaces.md) you can use.

You can also [bring in what Claude or ChatGPT already remembers about
you](import-memory.md). If something looks wrong, read the
[frequently asked questions](faq.md).

## Who to ask

Your administrator runs Hivemind for your organization, creates accounts and
decides who can use which space. Contact: `<support-contact>`.
