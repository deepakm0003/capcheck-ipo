from decimal import Decimal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from capcheck.audit.chain import (
    AuditLog,
    InMemoryAuditStore,
    canonical_json,
    issue_checkpoint,
    verify_against_checkpoint,
    verify_chain,
)


def make_log(n: int = 5) -> AuditLog:
    log = AuditLog(InMemoryAuditStore())
    for i in range(n):
        log.record(actor="analyst-1", role="analyst", action="correct_field", entity="extracted_field",
                   entity_id=f"f{i}", before={"value": Decimal("852.09")}, after={"value": Decimal("852.18")},
                   reason="RHP is the primary source", version=i + 1)
    return log


def test_canonical_json_is_deterministic():
    assert canonical_json({"b": Decimal("1.10"), "a": "₹"}) == '{"a":"₹","b":"1.10"}'.encode()


def test_intact_chain_verifies():
    log = make_log()
    result = verify_chain(log.store.all())
    assert result.ok and result.checked == 5


def test_editing_an_event_is_detected():
    events = make_log().store.all()
    events[2] = events[2].model_copy(update={"reason": "changed quietly"})
    result = verify_chain(events)
    assert not result.ok and result.first_bad_seq == 3


def test_deleting_a_middle_event_is_detected():
    events = make_log().store.all()
    del events[1]
    assert not verify_chain(events).ok


def test_tail_deletion_needs_checkpoint():
    key = Ed25519PrivateKey.generate()
    events = make_log().store.all()
    cp = issue_checkpoint(events, key)
    truncated = events[:3]
    assert verify_chain(truncated).ok  # a plain chain cannot see this...
    result = verify_against_checkpoint(truncated, cp, key.public_key())
    assert not result.ok and "truncated" in result.reason  # ...the signed checkpoint can


def test_full_rewrite_needs_checkpoint():
    key = Ed25519PrivateKey.generate()
    cp = issue_checkpoint(make_log().store.all(), key)
    # An attacker with DB access rebuilds a different but self-consistent chain.
    forged = AuditLog(InMemoryAuditStore())
    for i in range(5):
        forged.record(actor="admin", role="admin", action="correct_field", entity="extracted_field",
                      entity_id=f"f{i}", reason="rewritten")
    events = forged.store.all()
    assert verify_chain(events).ok
    result = verify_against_checkpoint(events, cp, key.public_key())
    assert not result.ok and "rewritten" in result.reason


def test_forged_checkpoint_signature_rejected():
    key, other = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    events = make_log().store.all()
    cp = issue_checkpoint(events, other)
    assert verify_against_checkpoint(events, cp, key.public_key()).reason == "checkpoint signature invalid"


def test_appending_after_checkpoint_still_verifies():
    key = Ed25519PrivateKey.generate()
    log = make_log(3)
    cp = issue_checkpoint(log.store.all(), key)
    log.record(actor="checker-1", role="checker", action="approve", entity="ic_note")
    assert verify_against_checkpoint(log.store.all(), cp, key.public_key()).ok
