"""D3a closed actor contexts and private-version publication, before verifier assembly."""
from dataclasses import replace

import pytest

from tests.test_auth_directory_config import uid
from tests.auth_store_fixtures import secret_store


def secret_ref():
    from hivemind_identity.directory_values import SecretReference
    return SecretReference('encrypted_storage',uid(801),uid(802),uid(803),'oidc_client_secret')


def test_private_version_is_exact_idempotent_and_never_overwritten(secret_store):
    from live_mem.core.auth_oidc_secrets import SecretRefusal
    store,_=secret_store;ref=secret_ref()
    first=store.publish(ref,uid(804),b'installed client secret')
    assert b'installed client secret' not in first
    assert store.publish(ref,uid(804),b'installed client secret') == first
    assert store.resolve(ref,uid(804)) == b'installed client secret'
    with pytest.raises(SecretRefusal):store.publish(ref,uid(804),b'another secret')
    with pytest.raises(SecretRefusal):store.resolve(ref,uid(805))
    assert store.resolve(ref,uid(804)) == b'installed client secret'


def test_crash_before_publication_reuses_fsynced_pending_ciphertext(secret_store,monkeypatch):
    import os
    from live_mem.core.auth_oidc_secrets import SecretRefusal,PrivateOidcStore
    store,path=secret_store;ref=secret_ref();link=os.link
    with monkeypatch.context() as patch:
        patch.setattr(os,'link',lambda source,target,**kw: (_ for _ in ()).throw(OSError('crash before sealed publication'))
                      if target.endswith('.sealed') else link(source,target,**kw))
        with pytest.raises(SecretRefusal):store.publish(ref,uid(804),b'kept')
    pending=next(store.directory.glob('*.pending')).read_bytes()
    store.close();restarted=PrivateOidcStore(path,uid(800))
    try:
        assert restarted.publish(ref,uid(804),b'kept') == pending
        assert restarted.resolve(ref,uid(804)) == b'kept'
    finally:restarted.close()


def test_corrupt_ambiguous_pending_and_foreign_owner_cannot_clear_history(secret_store):
    from live_mem.core.auth_oidc_secrets import SecretRefusal,PrivateOidcStore
    store,path=secret_store;ref=secret_ref()
    with pytest.raises(SecretRefusal):PrivateOidcStore(path,uid(800))
    original=store.publish(ref,uid(804),b'kept')
    target=next(store.directory.glob('*.sealed'))
    target.with_suffix('.pending').write_bytes(b'ambiguous')
    target.with_suffix('.pending').chmod(0o600)
    with pytest.raises(SecretRefusal):store.publish(ref,uid(804),b'kept')
    assert target.read_bytes()==original


def test_store_rejects_any_corrupt_retained_frame_at_restart(secret_store):
    from live_mem.core.auth_oidc_secrets import SecretRefusal,PrivateOidcStore
    store,path=secret_store;store.publish(secret_ref(),uid(804),b'kept');store.close()
    next(store.directory.glob('*.sealed')).write_bytes(b'corrupt')
    with pytest.raises(SecretRefusal):PrivateOidcStore(path,uid(800))


def test_private_names_reserve_crash_links_without_poisoning_existing_versions(secret_store,monkeypatch):
    import base64
    import hashlib
    import os
    from live_mem.core.auth_oidc_secrets import SecretRefusal,PrivateOidcStore,encoded
    store,path=secret_store;ref=secret_ref()
    # Real physical bound: 3,998 sealed versions + owner.lock leave two names
    # for pending/sealed publication, even if the process dies between links.
    for index in range(3998):
        item=replace(ref,secret_version_id=uid(10000+index))
        binding=store._binding(item,uid(804));nonce=index.to_bytes(12,'big')
        frame=encoded(dict(binding,nonce=base64.b64encode(nonce).decode(),
            ciphertext=base64.b64encode(store.cipher.encrypt(nonce,b'kept',encoded(binding))).decode(),
            plaintext_sha256=hashlib.sha256(b'kept').hexdigest()))
        target=store.directory/(item.secret_id+'.'+item.secret_version_id+'.sealed')
        target.write_bytes(frame);target.chmod(0o600)
    unlink=os.unlink
    with monkeypatch.context() as patch:
        patch.setattr(os,'unlink',lambda *a,**kw:(_ for _ in ()).throw(OSError('crash after link')))
        with pytest.raises(SecretRefusal):store.publish(ref,uid(804),b'kept')
    assert len(list(store.directory.iterdir())) == 4001
    pending=next(store.directory.glob('*.pending')).read_bytes()
    store.close();restarted=PrivateOidcStore(path,uid(800))
    try:
        assert restarted.publish(ref,uid(804),b'kept') == pending
        assert len(list(restarted.directory.iterdir())) == 4000
        before={p.name:p.read_bytes() for p in restarted.directory.iterdir()}
        with pytest.raises(SecretRefusal):
            restarted.publish(replace(ref,secret_version_id=uid(900)),uid(804),b'new')
        assert {p.name:p.read_bytes() for p in restarted.directory.iterdir()} == before
        assert restarted.resolve(ref,uid(804)) == b'kept'
    finally:restarted.close()


def test_replaced_owner_lock_cannot_publish_or_resolve_under_old_flock(secret_store):
    from live_mem.core.auth_oidc_secrets import SecretRefusal,PrivateOidcStore
    store,path=secret_store;ref=secret_ref();store.publish(ref,uid(804),b'kept')
    lock=store.directory/'owner.lock';lock.unlink();lock.write_bytes(b'');lock.chmod(0o600)
    # A new owner may take the new inode. The old fd must grant no publication.
    replacement=PrivateOidcStore(path,uid(800))
    try:
        before={p.name:p.read_bytes() for p in store.directory.iterdir()}
        with pytest.raises(SecretRefusal):store.publish(replace(ref,secret_version_id=uid(900)),uid(804),b'new')
        with pytest.raises(SecretRefusal):store.resolve(ref,uid(804))
        assert {p.name:p.read_bytes() for p in store.directory.iterdir()} == before
    finally:replacement.close()


def test_parent_symlink_rebind_refuses_private_operation_without_publication(secret_store):
    from live_mem.core.auth_oidc_secrets import SecretRefusal
    store,path=secret_store;ref=secret_ref();store.publish(ref,uid(804),b'kept')
    parent=store.directory.parent;renamed=parent.with_name(parent.name+'-moved')
    parent.rename(renamed);parent.symlink_to(renamed,target_is_directory=True)
    try:
        before={p.name:p.read_bytes() for p in store.directory.iterdir()}
        with pytest.raises(SecretRefusal):store.publish(replace(ref,secret_version_id=uid(900)),uid(804),b'new')
        with pytest.raises(SecretRefusal):store.resolve(ref,uid(804))
        assert {p.name:p.read_bytes() for p in store.directory.iterdir()} == before
    finally:
        parent.unlink();renamed.rename(parent)


def test_complete_proof_bound_retains_envelope_ciphertext_and_exact_restart(secret_store,monkeypatch):
    import os
    from hivemind_identity.resource_values import SoftwareSecretReference
    from live_mem.core.auth_oidc_secrets import PrivateOidcStore,SecretRefusal,MAX_FRAME
    store,path=secret_store
    ref=SoftwareSecretReference('encrypted_storage',uid(801),uid(910),uid(911),'oidc_admission_proof')
    # Every response allows 1MiB; serialization of three raw documents and binding
    # needs a distinct closed 4MiB proof ceiling, then base64 expands the frame.
    content=b'p'*(4*1024*1024)
    link=os.link
    with monkeypatch.context() as patch:
        patch.setattr(os,'link',lambda source,target,**kw: (_ for _ in ()).throw(OSError('interrupted before sealed'))
                      if target.endswith('.sealed') else link(source,target,**kw))
        with pytest.raises(SecretRefusal):store.publish(ref,uid(912),content)
    pending=(store.directory/(ref.secret_id+'.'+ref.secret_version_id+'.pending')).read_bytes()
    assert 4*1024*1024<len(pending)<=MAX_FRAME
    store.close();restarted=PrivateOidcStore(path,uid(800))
    try:
        assert restarted.publish(ref,uid(912),content)==pending
        assert restarted.resolve(ref,uid(912))==content
        with pytest.raises(SecretRefusal):restarted.publish(ref,uid(912),content+b'p')
    finally:restarted.close()


def test_crash_during_private_write_never_publishes_a_torn_pending(secret_store,monkeypatch):
    import os
    from live_mem.core.auth_oidc_secrets import PrivateOidcStore,SecretRefusal
    store,path=secret_store;opened=os.fdopen
    class PartialWrite:
        def __init__(self,file):self.file=file
        def __enter__(self):return self
        def __exit__(self,*args):self.file.close()
        def write(self,data):self.file.write(data[:7]);self.file.flush();raise OSError('simulated crash during write')
    with monkeypatch.context() as patch:
        patch.setattr(os,'fdopen',lambda *a,**kw:PartialWrite(opened(*a,**kw)))
        with pytest.raises(SecretRefusal):store.publish(secret_ref(),uid(804),b'kept')
    store.close()
    restarted=PrivateOidcStore(path,uid(800))
    try:
        assert not list(restarted.directory.glob('*.pending'))
        assert restarted.publish(secret_ref(),uid(804),b'kept')
        assert restarted.resolve(secret_ref(),uid(804))==b'kept'
    finally:restarted.close()


def test_inventory_never_observes_worker_partial_publication(secret_store,monkeypatch):
    import os
    import threading
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as WorkerTimeout
    store,_=secret_store;ref=secret_ref();store.publish(ref,uid(804),b'kept')
    opened=os.fdopen;entered=threading.Event();release=threading.Event();started=threading.Event()
    class PausedWrite:
        def __init__(self,file):self.file=file
        def __enter__(self):return self
        def __exit__(self,*args):self.file.close()
        def write(self,data):
            entered.set()
            assert release.wait(5)
            return self.file.write(data)
        def flush(self):self.file.flush()
    def resolve():
        started.set();return store.resolve(ref,uid(804))
    with ThreadPoolExecutor(2) as pool,monkeypatch.context() as patch:
        patch.setattr(os,'fdopen',lambda *a,**kw:PausedWrite(opened(*a,**kw)))
        writer=pool.submit(store.publish,replace(ref,secret_version_id=uid(901)),uid(804),b'new')
        try:
            assert entered.wait(5)
            reader=pool.submit(resolve);assert started.wait(5)
            with pytest.raises(WorkerTimeout):
                reader.result(timeout=0.25)
        finally:release.set()
        writer.result(5)
        assert reader.result(5)==b'kept'
    assert not list(store.directory.glob('*.staging'))


def test_cleanup_removes_only_validated_staging_link_and_keeps_published_inode(secret_store,monkeypatch):
    import os
    from live_mem.core.auth_oidc_secrets import PrivateOidcStore,SecretRefusal
    store,path=secret_store;ref=secret_ref();link=os.link
    def crash(source,target,**kwargs):
        if target.endswith('.sealed'):raise OSError('crash before sealing')
        return link(source,target,**kwargs)
    monkeypatch.setattr(os,'link',crash)
    with pytest.raises(SecretRefusal):store.publish(ref,uid(804),b'exact retained bytes')
    pending=store.directory/(ref.secret_id+'.'+ref.secret_version_id+'.pending')
    retained=pending.read_bytes();staging=store.directory/(uid(9911)+'.staging')
    link(pending,staging)
    inode=pending.stat().st_ino;store.close()
    monkeypatch.setattr(os,'link',link)
    replacement=PrivateOidcStore(path,uid(800))
    try:
        assert not staging.exists() and pending.stat().st_ino==inode
        assert pending.read_bytes()==retained
        assert replacement._inventory()[1]==2  # owner.lock + exact published pending.
        assert replacement.publish(ref,uid(804),b'exact retained bytes')==retained
        assert replacement.resolve(ref,uid(804))==b'exact retained bytes'
    finally:replacement.close()


def test_unsafe_staging_is_not_deleted_or_treated_as_a_published_version(secret_store):
    from live_mem.core.auth_oidc_secrets import PrivateOidcStore,SecretRefusal
    store,path=secret_store
    staged=store.directory/(uid(9922)+'.staging');staged.write_bytes(b'partial');staged.chmod(0o644)
    store.close()
    with pytest.raises(SecretRefusal):PrivateOidcStore(path,uid(800))
    assert staged.read_bytes()==b'partial'


@pytest.mark.parametrize('crash_at',[1,2,3,4,5])
def test_each_private_fsync_boundary_restarts_without_replacing_published_ciphertext(secret_store,monkeypatch,crash_at):
    import os
    from live_mem.core.auth_oidc_secrets import PrivateOidcStore,SecretRefusal
    store,path=secret_store;ref=secret_ref();fsync=os.fsync;seen=[]
    def crash(fd):
        seen.append(fd)
        if len(seen)==crash_at:raise OSError('injected durability failure')
        return fsync(fd)
    monkeypatch.setattr(os,'fsync',crash)
    with pytest.raises(SecretRefusal):store.publish(ref,uid(804),b'closed publication')
    retained={p.suffix:p.read_bytes() for p in store.directory.iterdir() if p.suffix in ('.pending','.sealed')}
    assert len(list(store.directory.iterdir()))<=3  # owner plus at most two links.
    store.close();monkeypatch.setattr(os,'fsync',fsync)
    replacement=PrivateOidcStore(path,uid(800))
    try:
        assert not list(replacement.directory.glob('*.staging'))
        completed=replacement.publish(ref,uid(804),b'closed publication')
        assert all(body==completed for body in retained.values())
        assert replacement.resolve(ref,uid(804))==b'closed publication'
    finally:replacement.close()
