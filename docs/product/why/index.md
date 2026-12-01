# Why Hivemind

This page explains why we built Hivemind and why it asks agents to write
notes.

We built Hivemind while using agents on real projects. We wanted to trust them
with more of the work, including operational decisions with real consequences.
That means being confident that an agent is acting on the team's current
decisions, with the right constraints and a way to check its sources.

Our ultimate goal is for agents to make high-impact operational decisions
autonomously, within the responsibilities an organization chooses to delegate.
Getting there requires the knowledge behind those decisions to carry across
sessions and agents. A correction made yesterday needs to inform the action an
agent takes tomorrow.

That is why Hivemind asks agents to leave notes as they work, rather than
automatically recording every message. Those notes help the next agent pick up
where the work left off. The organization's documents give it a deeper body of
knowledge to draw on.

## Leave context the next agent can use

A conversation includes the options explored, the attempts that failed, and
the reasoning that led to a choice. Hivemind asks the agent doing the work to
state what should carry forward, while that context is still available.

A useful note records more than a conclusion. It can explain who made the
decision, where and when it applies, and the reasoning behind it. It keeps
proposals distinct from decisions, so the next agent can see what is settled
and what remains open.

Agents leave their notes in `short`, a shared record of work in progress.
Consolidation turns those notes into `mid`, a project handbook maintained
according to the project's rules. `long` lets agents search archived versions
of that handbook to revisit earlier decisions and the reasoning recorded at
the time.

When a decision changes, the update takes precedence within the project. The
earlier version can still explain the history, but it should no longer guide
the next action. Notes record who contributed an update and when, while
documentary passages point back to their source. The next agent can check both
what applies now and where that understanding came from.

We use this for our own product strategy. Agents draft analyses and review
each other's work in the same space. When we withdrew a competitive score
because its method was flawed, we recorded the withdrawal in the shared
context. An agent returning to that analysis can immediately start from the
fact that the score must no longer be used.

## Build collective intelligence across the organization

Our ambition with Hivemind is to turn what an organization knows and learns
into a collective intelligence its agents can draw on. Documents, experience
and ongoing work feed a shared understanding, so knowledge developed in one
part of the organization can inform action in another.

Working notes capture what the team is learning as it acts. Document ingestion
gives agents access to the knowledge the organization has already built:
clinical protocols, operating manuals, HR policies, financial guidelines and
other reference material.

Hivemind ingests these documents directly, organizing their contents and
connecting the concepts they describe. Agents can explore this body of
knowledge and consult the source passages behind it. The corpus has its own
place in memory, so a manual or a policy does not have to be condensed into
project notes to be useful.

A maintenance finding may help explain a quality issue or inform production
planning. It can also matter to a finance agent assessing the cost of
downtime. Agents approaching these different tasks should be able to use the
same finding, connect it to the relevant procedures and build on the decisions
already made.

In healthcare, an agent may need to read a protocol in the context of a
particular case. In HR, it may need to relate a policy to an exception
recorded earlier. Each function has different knowledge and responsibilities,
but its agents need the same ability to work from what applies now and check
the sources behind it.

Hivemind adapts to each workflow through memory rules and ontologies shaped
around the organization's knowledge and practices. Foundations developed for
one use case can be reused and tailored to another.

For the agents doing the work, this means a clear place to begin. Working
notes establish where the project stands and which decisions apply. The
document corpus lets them investigate the details behind their next decision.

## The confidence to delegate

An organization spends years developing its judgement: learning what works,
handling exceptions and understanding the consequences of its decisions. Its
agents should be able to draw on that experience and carry it forward as they
work.

We are building Hivemind so that this collective knowledge can support agents
taking responsibility for entire operational workflows. Each new case should
benefit from what the organization has already learned, wherever that
knowledge comes from and whichever agent takes over.

Our ambition is a future where organizations can trust autonomous agents with
consequential decisions and entire operations at scale. People can set a more
ambitious course, with agents drawing on the organization's collective
knowledge to carry it through. Every project should leave the organization
better equipped for the next, ready to pursue goals it once thought
impossible.

## Next

- To see one agent resume another agent's decision, follow the
  [tutorial](../tutorials/share-a-decision.md).
- To learn spaces, rules and horizons, read the
  [concepts](../concepts/index.md).
- To install Hivemind or join an existing instance,
  [choose a path](../start/index.md).
