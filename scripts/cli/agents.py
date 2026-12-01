"""Prepare and submit owned-agent creation through the Portal account API."""

import json
import shlex

import click

from .admin_commands import arguments_file
from .display import show_json


LEVELS = {
    "read": ["read"],
    "write": ["read", "write"],
    "manage": ["manage", "read", "write"],
}
INVENTORY_PATH = "/api/auth17/browser/access"
PORTAL_AGENTS = "/#/account/agents"
TOKEN_PRESETS = (1, 7, 30, 90, 365)
TOKEN_DAYS = click.IntRange(1, 365)


async def _inventory(client):
    answer = await client.request("GET", INVENTORY_PATH)
    if answer.get("status") not in (None, "ok") or not answer.get("user_id"):
        raise click.ClickException("Account access inventory unavailable. Check your user session.")

    personal_rows = answer.get("personal_spaces")
    if not isinstance(personal_rows, list):
        raise click.ClickException("Account access inventory has an unexpected shape.")
    personal_spaces = set()
    for row in personal_rows:
        identifier = row.get("space_id") if isinstance(row, dict) else None
        if not isinstance(identifier, str) or not identifier:
            raise click.ClickException("Account access inventory has an unexpected shape.")
        personal_spaces.add(identifier)

    resources = {}
    for kind in ("space", "project"):
        rows = answer.get(f"{kind}s")
        if not isinstance(rows, list):
            raise click.ClickException("Account access inventory has an unexpected shape.")
        for row in rows:
            identifier = row.get(f"{kind}_id") if isinstance(row, dict) else None
            actions = row.get("actions") if isinstance(row, dict) else None
            if (not isinstance(identifier, str) or not identifier or not identifier.isprintable()
                    or not isinstance(actions, list) or not all(isinstance(action, str) for action in actions)
                    or (kind, identifier) in resources):
                raise click.ClickException("Account access inventory has an unexpected shape.")
            resources[kind, identifier] = set(actions)
    return resources, personal_spaces


def _grant(kind, selection):
    identifier, separator, level = selection.partition(":")
    level = level if separator else "read"
    if not identifier.strip() or level not in LEVELS:
        raise click.UsageError(f"Use {kind.upper()}[:read|write|manage].")
    return {"resource_kind": kind, "resource_id": identifier.strip(), "actions": LEVELS[level]}


def _validate(request, inventory):
    if (set(request) != {"name", "resources"} or not isinstance(request["name"], str)
            or not request["name"].strip() or len(request["name"]) > 256
            or not isinstance(request["resources"], list)):
        raise click.UsageError("Use an agent name of 1–256 characters and a list of named grants.")

    seen = set()
    for resource in request["resources"]:
        if not isinstance(resource, dict) or set(resource) != {"resource_kind", "resource_id", "actions"}:
            raise click.UsageError("The request must contain named space or project grants.")
        kind, identifier, actions = resource["resource_kind"], resource["resource_id"], resource["actions"]
        if (kind not in ("space", "project") or not isinstance(identifier, str) or not identifier or not identifier.isprintable()
                or not isinstance(actions, list) or not all(isinstance(action, str) for action in actions)
                or sorted(actions) not in LEVELS.values()):
            raise click.UsageError("The request contains an invalid grant.")
        key = kind, identifier
        if key in seen:
            raise click.UsageError("The request contains a duplicate grant.")
        if not set(actions) <= inventory.get(key, set()):
            raise click.ClickException(f"Cannot grant the requested access to {kind} {identifier}.")
        seen.add(key)


def _choose_access(inventory, spaces, shared_spaces, personal_spaces):
    projects = sorted(identifier for (kind, identifier), actions in inventory.items()
                      if kind == "project" and "read" in actions)
    choices = (["all"] if shared_spaces else []) + (["choose"] if spaces or projects else []) + ["none"]
    if shared_spaces:
        click.echo(f"all — Give access to all {len(shared_spaces)} available shared spaces.", err=True)
    if spaces or projects:
        click.echo("choose — Choose individual spaces or a project.", err=True)
    click.echo("none — No access.", err=True)
    mode = click.prompt("Grant space access", type=click.Choice(choices),
                        default="all" if shared_spaces else "none", err=True)
    if mode == "all":
        levels = [level for level, actions in LEVELS.items()
                  if any(set(actions) <= inventory["space", space] for space in shared_spaces)]
        return mode, click.prompt("Access level", type=click.Choice(levels), default="read", err=True), (), None
    if mode == "choose":
        for kind, identifiers in (("space", spaces), ("project", projects)):
            for identifier in identifiers:
                levels = [level for level, actions in LEVELS.items()
                          if set(actions) <= inventory[kind, identifier]]
                label = f"{identifier} (Personal space)" if kind == "space" and identifier in personal_spaces else identifier
                click.echo(f"  {kind} {label} ({', '.join(levels)})", err=True)
        grants = click.prompt("Space grants (comma-separated SPACE[:LEVEL])", default="", show_default=False, err=True)
        project = None
        if projects:
            project = click.prompt("Optional project grant (PROJECT[:LEVEL])", default="", show_default=False, err=True) or None
        return mode, None, tuple(grant.strip() for grant in grants.split(",") if grant.strip()), project
    return mode, None, (), None


def _show_grants(request, personal_spaces, *, err=False):
    resources = request["resources"]
    count = sum(resource["resource_kind"] == "space" for resource in resources)
    click.echo(f"{count} space grants.", err=err)
    if not resources:
        click.echo("No access.", err=err)
    for resource in resources:
        kind, identifier = resource["resource_kind"], resource["resource_id"]
        actions = resource["actions"]
        label = "Read" + (" + write" if "write" in actions else "") + (" + manage" if "manage" in actions else "")
        scope = " (also applies to linked spaces)" if kind == "project" else ""
        resource_label = f"{identifier} (Personal space)" if kind == "space" and identifier in personal_spaces else identifier
        click.echo(f"  {kind} {resource_label} — {label}{scope}", err=err)


async def create_agent(client, *, name, all_spaces, grants, no_access, level, project,
                       prepare, request_file, confirm, json_output):
    if not hasattr(client, "native_action"):
        raise click.UsageError("Agent creation requires a Portal account session. Use --user.")

    selected = bool(grants or project)
    if request_file:
        if name is not None or any((all_spaces, selected, no_access, level, prepare)) or not confirm:
            raise click.UsageError("Submit the reviewed request with agent create --request FILE --confirm.")
        try:
            request = arguments_file(request_file)
        except (ValueError, OSError):
            raise click.ClickException("Could not read the prepared agent request as a JSON object.") from None
        inventory, personal_spaces = await _inventory(client)
    else:
        if confirm:
            raise click.UsageError("--confirm requires --request FILE. Review the prepared request before submitting.")
        if sum((all_spaces, selected, no_access)) > 1 or (level and not all_spaces):
            raise click.UsageError("Choose one access mode. --level applies only to --all-spaces.")
        mode = "all" if all_spaces else "choose" if selected else "none" if no_access else None
        if prepare and (name is None or mode is None):
            raise click.UsageError("--prepare requires a name and an explicit access mode.")
        if not prepare and not click.get_text_stream("stdin").isatty():
            raise click.UsageError("For unattended creation, use --prepare and then --request FILE --confirm.")

        inventory, personal_spaces = await _inventory(client)
        spaces = sorted(identifier for (kind, identifier), actions in inventory.items()
                        if kind == "space" and "read" in actions)
        shared_spaces = [space for space in spaces if space not in personal_spaces]
        if name is None:
            name = click.prompt("Agent name", err=True)
        if mode is None:
            mode, level, grants, project = _choose_access(inventory, spaces, shared_spaces, personal_spaces)
        resources = []
        if mode == "all":
            if not shared_spaces:
                raise click.UsageError("No available shared spaces to grant. Choose --no-access to proceed.")
            actions = LEVELS[level or "read"]
            grantable = {space for space in shared_spaces if set(actions) <= inventory["space", space]}
            if not grantable:
                raise click.ClickException("Cannot grant the requested access to any shared space.")
            resources = [{"resource_kind": "space", "resource_id": space,
                          "actions": actions if space in grantable else LEVELS["read"]}
                         for space in shared_spaces]
        elif mode == "choose":
            resources = [_grant("space", grant) for grant in grants]
            if project:
                resources.append(_grant("project", project))
            if not resources:
                raise click.UsageError("Choose at least one grant or select No access.")
        request = {"name": name.strip(), "resources": resources}

    _validate(request, inventory)
    if prepare:
        show_json(request)
        return 0
    if not request_file:
        click.echo(f"Create agent {json.dumps(request['name'], ensure_ascii=False)}", err=True)
        _show_grants(request, personal_spaces, err=True)
        if mode == "all":
            click.echo("Future spaces need a separate grant.", err=True)
        if not click.confirm("Create agent with these grants?", default=False, err=True):
            click.echo("Agent creation cancelled.", err=True)
            return 0

    receipt = await client.native_action("self.agents", request)
    agent_id = receipt.get("agent_id")
    if receipt.get("status") == "committed" and isinstance(agent_id, str) and agent_id and agent_id.isprintable():
        portal = f"{client.base_url}{PORTAL_AGENTS}"
        token_command = shlex.join(["agent", "issue-token", agent_id])
        if json_output:
            show_json({**receipt, "initial_grants": request["resources"],
                       "token_portal": portal, "token_command": token_command})
        else:
            click.echo(f"Agent created: {agent_id}")
            _show_grants(request, personal_spaces)
            click.echo(f"Issue API token: {token_command}")
            click.echo(f"Account → Agents: {portal}")
        return 0

    if receipt.get("status") in ("unknown", "committed"):
        if receipt["status"] == "committed":
            receipt = {**receipt, "server_status": "committed"}
        receipt = {**receipt, "status": "unknown", "prepared_request": request}
        if not json_output:
            click.echo("Creation unconfirmed. Save the receipt and inspect Account → Agents before retrying.", err=True)
            if receipt.get("retry"):
                click.echo("Use access retry REQUEST.json RECEIPT.json --confirm for the same request.", err=True)
    show_json(receipt)
    return 1



def _prompt_token_choice(label, options, default):
    while True:
        click.echo(f"{label} ({'/'.join(options)}) [{default}]: ", err=True, nl=False)
        answer = click.get_text_stream("stdin").readline()
        if not answer:
            raise click.Abort()
        answer = answer.strip().lower() or default
        if answer in options:
            return answer


def _token_duration():
    presets = tuple(map(str, TOKEN_PRESETS))
    choice = _prompt_token_choice("Duration in days", (*presets, "custom"), presets[0])
    if choice != "custom":
        return int(choice)
    while True:
        click.echo("Custom duration in whole days (1–365): ", err=True, nl=False)
        answer = click.get_text_stream("stdin").readline()
        if not answer:
            raise click.Abort()
        try:
            return TOKEN_DAYS.convert(answer.strip(), None, None)
        except click.BadParameter:
            click.echo("Enter a whole number from 1 to 365.", err=True)


async def issue_agent_token(client, *, agent_id, days, portal, json_output):
    """Review an API token request and hand it off to the Portal."""
    from .user_session import UserSessionClient

    if not isinstance(client, UserSessionClient):
        raise click.UsageError("API token issuance requires a Portal account session. Use --user.")
    if portal and days is None:
        raise click.UsageError("--portal requires an explicit duration with --days.")

    inventory = await client.request("GET", INVENTORY_PATH)
    user_id = inventory.get("user_id")
    agents = inventory.get("agents")
    if (inventory.get("status") not in (None, "ok") or not isinstance(user_id, str)
            or not user_id or not isinstance(agents, list)):
        raise click.ClickException("Account agent inventory unavailable. Check your user session.")

    identifier = str(agent_id)
    matches = [row for row in agents if isinstance(row, dict) and row.get("agent_id") == identifier]
    if len(matches) != 1:
        raise click.ClickException("Choose an active agent owned by your Portal account.")
    agent = matches[0]
    if (agent.get("status") != "active" or agent.get("association_kind") != "user"
            or agent.get("associated_principal_id") != user_id):
        raise click.ClickException("Choose an active agent owned by your Portal account.")

    name = agent.get("display_name")
    if not isinstance(name, str) or not name.strip():
        name = identifier
    if days is None:
        days = _token_duration()
    duration = f"{days} day" if days == 1 else f"{days} days"
    label = json.dumps(name, ensure_ascii=True)
    if not portal:
        click.echo(f"Issue API token for {label} ({identifier}) · {duration}.", err=True)
        choice = _prompt_token_choice("Continue in Portal or Later", ("portal", "later"), "later")
        portal = choice == "portal"

    handoff = {"agent_id": identifier, "agent_name": name, "expires_in_days": days}
    if portal:
        handoff.update(status="portal_confirmation_required", portal=f"{client.base_url}{PORTAL_AGENTS}")
    else:
        handoff["status"] = "deferred"
    if json_output:
        show_json(handoff)
    elif portal:
        option = duration if days in TOKEN_PRESETS else f"Custom, then enter {days}"
        click.echo(f"Open {handoff['portal']}")
        click.echo(f"Select {label} ({identifier}), choose Issue API token, then select {option}.")
        click.echo("Complete any identity confirmation in the Portal, then save the token when it is shown.")
    else:
        click.echo("API token deferred. You can return to this agent later.")
