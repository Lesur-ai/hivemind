"""Public P9 guards for Hivemind rules templates and the non-clinical demo."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RULES_DIR = ROOT / "RULES"
TEMPLATES = (
    "book.memory.bank.md",
    "live-mem.standard.memory.bank.md",
    "medical.memory.bank.md",
    "personal.memory.bank.md",
    "presales.memory.bank.md",
    "product.management.memory.bank.md",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_personal_rules_fingerprint_matches_shipped_content() -> None:
    from hashlib import sha256
    from live_mem.core.bank_template import PERSONAL_BANK, PERSONAL_RULES_SHA256
    rules = (RULES_DIR / 'personal.memory.bank.md').read_bytes()
    assert sha256(rules).hexdigest() == PERSONAL_RULES_SHA256
    assert set(PERSONAL_BANK) == {'activeContext.md', 'profile.md', 'preferences.md',
                                  'activities.md', 'environment.md', 'knowledge.md', 'journal.md'}
    text = rules.decode('utf-8')
    for filename, skeleton in PERSONAL_BANK.items():
        assert skeleton in text, filename


def test_templates_use_hivemind_identity_and_bounded_authority() -> None:
    forbidden = (
        "live memory v",
        "only source of truth",
        "single source of truth",
        "starts from zero",
        "depends entirely",
    )

    for filename in TEMPLATES:
        text = _read(RULES_DIR / filename)
        first_line = text.splitlines()[0]
        lowered = text.lower()
        assert "Hivemind" in first_line, filename
        for phrase in forbidden:
            assert phrase not in lowered, f"{filename}: forbidden absolute claim {phrase!r}"


def test_rules_readmes_match_real_mutability_cli_and_paths() -> None:
    for filename in ("README.md", "README.fr.md"):
        text = _read(RULES_DIR / filename)
        assert "space_update_rules" in text
        assert "`manage`" in text
        assert "space update-rules" in text
        assert "--description" in text
        assert "--rules-file RULES/live-mem.standard.memory.bank.md" in text
        assert "RULES/standard.memory.bank.md" not in text


def test_medical_template_is_strictly_non_clinical_and_human_verified() -> None:
    text = _read(RULES_DIR / "medical.memory.bank.md")
    flat_text = " ".join(text.split())

    required = (
        "Non-Clinical Health Notes",
        "synthetic or appropriately de-identified",
        "external clinical record",
        "qualified human must verify",
        "configured LLM",
        "Medical emergencies are outside Hivemind",
        "local emergency services",
        "never a clinical decision",
        "never a health correlation",
        "Never generate thresholds, alerts, diagnoses, treatment suggestions",
        "long/graph memory non-authoritative",
    )
    for phrase in required:
        assert phrase in flat_text

    forbidden = (
        "personalized alert thresholds",
        "flag alerts",
        "immediate actions to take",
        "therapeutic decisions currently",
        "perfect fidelity",
        "no data loss",
        "patientProfile.md",
        "emergencyProtocol.md",
    )
    lowered = flat_text.lower()
    for phrase in forbidden:
        assert phrase.lower() not in lowered


def test_agent_workflow_templates_follow_async_validated_consolidation() -> None:
    for filename in (
        "book.memory.bank.md",
        "live-mem.standard.memory.bank.md",
        "presales.memory.bank.md",
        "product.management.memory.bank.md",
    ):
        text = _read(RULES_DIR / filename)
        assert "meaningful new notes" in text, filename
        assert "user validation" in text, filename
        assert "Call `mid_consolidate` at most once" in text, filename
        assert "without polling or immediately re-reading the bank" in text, filename
        assert "At the end of every work session (always)" not in text, filename
        assert "Verify the bank reflects" not in text, filename


def test_rules_never_invent_metrics_or_offer_hidden_mid_write_to_agents() -> None:
    standard = _read(RULES_DIR / "live-mem.standard.memory.bank.md")
    book = _read(RULES_DIR / "book.memory.bank.md")
    product = _read(RULES_DIR / "product.management.memory.bank.md")

    assert "Never invent metrics" in standard
    assert "never estimate it" in standard
    assert "Track only measured word counts" in book
    assert "never estimate or invent a count" in book
    assert "calculated from an explicit target and measured word counts" in book
    assert "~50%" not in product
    assert "routine `read,write` agent cannot discover or invoke `mid_write`" in product
    assert "scripts/mcp_cli.py bank write" in product
    assert "via `mid_write` by an admin or agent" not in product


def _inclusio() -> str:
    return " ".join(_read(RULES_DIR / "inclusio.memory.bank.md").split())


def test_inclusio_register_writes_use_the_operator_path() -> None:
    text = _inclusio()

    assert "`mid_write`, an operator tool that requires `manage`" in text
    assert "an agent cannot discover or invoke it, whatever its token" in text
    assert "hands `$OPERATOR` a **handoff**" in text
    assert "A change is recorded only once that readback has succeeded" in text
    assert "the agent writes `deadlines.md` itself" not in text
    assert "Grant it knowingly" not in text

    for filename in ("README.md", "README.fr.md"):
        readme = _read(RULES_DIR / filename)
        row = next(line for line in readme.splitlines() if "`inclusio.memory.bank.md`" in line)
        assert "`manage`" in row and "`mid_write`" in row, filename


def test_inclusio_pending_register_changes_survive_consolidation() -> None:
    text = _inclusio()

    assert "its authority is the handoff file kept in the workspace" not in text
    assert "shared durable pending record" in text
    assert "survives loss of the agent workspace" in text
    assert "atomically refuses consolidation admission" in text
    assert "not operationally supported on the current Hivemind direct-bank-write path" in text
    assert "Synthetic qualification only" in text
    assert "cannot be waived under §21.4" in text
    assert "not a short-term note, which consolidation consumes" in text
    assert "No consolidation runs in a space that has a pending handoff" in text
    assert "make sure the space has no `PENDING` handoff" in text
    assert "`REGISTER UPDATE PENDING`" not in text
    assert "Check every `PENDING` handoff in the workspace" not in text
    assert "even if no workspace handoff exists" in text
    assert "only the qualified backend may clear it" in text
    assert "agent-applied marker cannot clear shared pending state" in text
    assert "shared durable pending records, their replicas and recovery copies" in text


def test_inclusio_register_writes_never_replay_a_stale_file() -> None:
    text = _inclusio()

    assert "a stale file silently erases every later change" in text
    assert "Immediately before writing, `$OPERATOR` re-reads the current register" in text
    assert "reconciled row by row onto the current register" in text
    assert "every other row identical to the pre-write read" in text
    assert "no consolidation job is queued or running in that space" in text
    assert "never replayed blindly" in text
    assert "backend-enforced expected-version check" in text
    assert "one stale writer must be rejected without changing the register" in text
    assert "two clients" in text and "workspace loss" in text
    assert "re-applies each damaged register from its local copy" not in text


def test_inclusio_consolidation_promises_no_automatic_restore() -> None:
    text = _inclusio()

    assert "Consolidation is not a transaction" in text
    assert "call `mid_consolidate` at most once, and return" in text
    assert "There is no automatic restore" in text
    assert "repairs each damaged register from its local copy through a reconciled handoff" in text
    assert "each register is identical to its local copy" in text
    assert "commit or restore" not in text
    assert "A failed check forces a restore" not in text


def test_inclusio_deadlines_carry_an_explicit_due_date() -> None:
    text = _inclusio()

    assert "| trigger date | due date | due basis | reminder date |" in text
    assert "`reminder date` is the due date minus the trigger's lead time" in text
    assert "a due date is never guessed" in text
    assert "Trigger, due and reminder dates are full `YYYY-MM-DD` calendar dates" in text
    assert "the variable precision of §8.1 does not apply to them" in text
    assert "When the source gives only a month or a year" in text
    assert "at the precision of §8.1" not in text
    assert "recompute the due date from its trigger date and due basis" in text
    assert "| effective date | reminder date |" not in text


def test_inclusio_minimises_direct_identifiers() -> None:
    text = _inclusio()

    assert "key | identity | institutional identifier | settings" in text
    assert "a pupil appears only by this key" in text
    assert "never the name or date of birth" in text
    assert "The minimum readable key is" not in text
    assert "carries the identity key" not in text


def test_inclusio_rectifies_archives_in_place_and_limits_purge_claims() -> None:
    text = _inclusio()

    assert "Wrong personal data held in an archive is rectified in the archive itself" in text
    assert "The archive itself stays unchanged; only a purge modifies it" not in text
    assert "long-term or graph memory derived from the bank" in text
    assert "`backup_delete` refuses retained compaction pre-images" in text
    assert "do not compact and do not push to long memory" in text
    assert "A location without that proof receives no identifiable data" in text


def test_inclusio_declares_provenance_and_licence() -> None:
    text = _inclusio()

    assert "Original Lesur.ai work" in text
    assert "Apache License 2.0" in text
